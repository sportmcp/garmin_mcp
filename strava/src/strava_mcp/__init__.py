"""Single-user Strava editor over local MCP stdio."""
import asyncio
import os
import re
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from playwright.async_api import Error as BrowserError, TimeoutError as BrowserTimeout, async_playwright
from playwright.sync_api import sync_playwright
from pydantic import Field

BASE = "https://www.strava.com"
Visibility = Literal["everyone", "followers", "only_me"]
RECENT_ACTIVITY_LIMIT = 50
ActivityLimit = Annotated[int, Field(ge=1, le=RECENT_ACTIVITY_LIMIT)]


class EditorError(RuntimeError):
    """Fixed diagnostic codes safe to return without logging page content."""


FIELDS = {
    "title": ('input[name="activity[name]"], input#activity_name, input#name, input#title, '
              'input[name="name"], input[name="title"], input#activity-name, input#activity-title',
              "Title|Titre|Activity (?:name|title)|(?:Nom|Titre) de l[’']activité"),
    "notes": ('textarea[name="activity[private_note]"], textarea#activity_private_note, '
              'textarea[name="private_note"], textarea[name="privateNote"], textarea#private_note, '
              'textarea#private-note, textarea#private-notes, textarea#privateNote, textarea#privateNotes, '
              'textarea[name="privateNotes"], textarea[name="private_notes"]',
              "Private notes?|Notes? privées?"),
    "description": ('textarea[name="activity[description]"], textarea#activity_description, '
                    'textarea#description, textarea[name="description"], textarea#activity-description, '
                    'textarea[class*="ActivityDescriptionEdit--mentions__input--"]',
                    "Description|Activity description|Description de l[’']activité"),
    "visibility": ('select[name="activity[visibility]"], select#activity_visibility, '
                   'select#visibility, select[name="visibility"], select#activity-visibility',
                   "Visibility|Visibilité|Who can see this activity.*|Qui peut voir cette activité.*"),
}
LABELS = {
    "everyone": "Everyone|Tout le monde",
    "followers": "Followers|Abonnés|Abonnés uniquement",
    "only_me": r"Only You|Only Me|Moi uniquement|Vous uniquement|Moi seulement|Vous uniquement \(privé\)",
}


def profile():
    path = Path(os.getenv("STRAVA_PROFILE", Path.home() / ".local/share/strava-browser-mcp/profile"))
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def login():
    """Use a regular browser window so Google sign-in remains interactive."""
    with sync_playwright() as pw:
        binary = os.getenv("STRAVA_CHROMIUM") or pw.chromium.executable_path
        subprocess.run([binary, f"--user-data-dir={profile()}", "--no-first-run",
                        BASE + "/login"], check=True)


class Session:
    def __init__(self, idle=600, *, sandbox=True):
        self.sandbox = sandbox
        self.idle = idle
        self.lock = asyncio.Lock()
        self.timer = self.context = self.driver = None

    async def close(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        context, self.context = self.context, None
        driver, self.driver = self.driver, None
        try:
            if context:
                await context.close()
        finally:
            if driver:
                await driver.stop()

    async def expire(self):
        async with self.lock:
            if self.timer is asyncio.current_task():
                self.timer = None
                await self.close()

    async def countdown(self):
        await asyncio.sleep(self.idle)
        await self.expire()

    @asynccontextmanager
    async def page(self):
        async with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            try:
                if not self.context:
                    self.driver = await async_playwright().start()
                    self.context = await self.driver.chromium.launch_persistent_context(
                        profile(), headless=True, channel="chromium",
                        executable_path=os.getenv("STRAVA_CHROMIUM"),
                        chromium_sandbox=self.sandbox,
                    )
                    self.context.set_default_timeout(12000)
                page = await self.context.new_page()
                try:
                    yield page
                finally:
                    await page.close()
            except BaseException:
                await self.close()
                raise
            else:
                self.timer = asyncio.create_task(self.countdown())


session = Session()


@asynccontextmanager
async def lifespan(server):
    try:
        yield {}
    finally:
        async with session.lock:
            await session.close()


mcp = FastMCP("Strava", lifespan=lifespan)


async def open_editor(page, activity_id):
    if not re.fullmatch(r"[1-9][0-9]{0,19}", activity_id):
        raise ValueError("Expected a numeric Strava activity ID")
    path = f"/activities/{activity_id}/edit"
    try:
        response = await page.goto(BASE + path, wait_until="domcontentloaded", timeout=30000)
    except BrowserTimeout as exc:
        raise EditorError("navigation_timeout") from exc
    except BrowserError as exc:
        raise EditorError("navigation_failed") from exc
    url = urlsplit(page.url)
    if url.path.startswith(("/login", "/session")) or url.hostname == "accounts.google.com":
        raise EditorError("login_required")
    if (not response or not response.ok or url.scheme != "https"
            or url.netloc != "www.strava.com" or url.path.rstrip("/") != path):
        raise EditorError("activity_unavailable")
    try:
        await field(page, "title").wait_for(state="visible", timeout=20000)
    except BrowserError as exc:
        if await page.locator('input[type="password"]').count():
            raise EditorError("login_required") from exc
        raise EditorError("title_unavailable") from exc


def field(page, key):
    selector, label = FIELDS[key]
    pattern = re.compile(rf"^({label})(?: *[：:*]| +[(].*?[)])? *$", re.I)
    tag = {"title": "input", "visibility": "select"}.get(key, "textarea")
    semantic = page.get_by_label(pattern).or_(page.get_by_placeholder(pattern))
    return page.locator(selector).or_(semantic.and_(page.locator(tag)))


# Strava keeps all three radios in the DOM when the menu is collapsed.
VISIBILITY_VALUES = {"everyone": "everyone", "followers": "followers_only", "only_me": "only_me"}


async def visibility_control(page, target=None):
    radios = page.locator('input[type="radio"][name="activity[visibility]"]')
    # The privacy component can mount after the title becomes visible.
    control = field(page, "visibility")
    if not await radios.count() and not await control.count():
        try:
            await radios.or_(control).first.wait_for(state="attached", timeout=1800)
        except BrowserTimeout:
            pass  # Older forms use labelled radios without the Strava name.
    if await radios.count():
        checked = page.locator('input[type="radio"][name="activity[visibility]"]:checked')
        await checked.first.wait_for(state="attached", timeout=1500)
        if await checked.count() != 1:
            raise RuntimeError("Missing or ambiguous visibility selection")
        current = await checked.input_value()
        if current not in VISIBILITY_VALUES.values():
            raise RuntimeError("Unknown visibility selection")
        if target is not None and current != VISIBILITY_VALUES[target]:
            value = VISIBILITY_VALUES[target]
            option = page.locator(f'input[type="radio"][name="activity[visibility]"][value="{value}"]')
            if await option.count() != 1 or await option.is_disabled():
                raise RuntimeError("Visibility unavailable")
            toggle = page.locator('[aria-controls="lv-activity[visibility]"][aria-expanded="false"]')
            if await toggle.count():
                await toggle.click()
            # The actual input may be visually hidden by Strava's custom styling.
            label = option.locator("xpath=ancestor::label[1]")
            if await label.count():
                await label.click()
            else:
                await option.check()
            if not await option.is_checked():
                raise RuntimeError("Visibility change not confirmed")
            current = await checked.input_value()
        return next(key for key, value in VISIBILITY_VALUES.items() if value == current)

    if await control.count():
        options = await visibility_options(control)
        if target is not None:
            if target not in options:
                raise ValueError("Visibility unavailable")
            await control.select_option(value=options[target])
        value = await control.input_value()
        for key, option in options.items():
            if value == option:
                return key
    else:
        for key, pattern in LABELS.items():
            radio = page.get_by_role("radio", name=re.compile(f"^({pattern})$", re.I))
            if await radio.count() == 1:
                if target == key:
                    await radio.check()
                if target in (None, key) and await radio.is_checked():
                    return key
    raise RuntimeError("Unrecognized visibility")


async def visibility_options(control):
    if await control.evaluate("el => el.tagName") != "SELECT":
        raise RuntimeError("Unrecognized visibility control")
    options = await control.locator("option").evaluate_all(
        "options => options.map(o => [o.value, o.label.trim()])")
    result = {}
    for value, label in options:
        for key, pattern in LABELS.items():
            if re.fullmatch(pattern, label, re.I) or (value == key and not label):
                if key in result or value in result.values():
                    raise RuntimeError("Ambiguous visibility")
                result[key] = value
    return result


async def read(page, keys):
    data = {}
    for key in keys:
        if key == "visibility":
            data[key] = await visibility_control(page)
        else:
            data[key] = await field(page, key).input_value()
    return data


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True))
async def list_strava_activities(limit: ActivityLimit = 10) -> dict:
    """List your latest Strava activities, newest first. Defaults to 10 (maximum 50).
    Returns activity IDs, links, titles, sports, start times, distances in metres,
    and durations in seconds when available. Use the activity ID to read or edit an activity.
    """
    from .training import recent_activities

    return await recent_activities(limit=limit)


@mcp.tool()
async def get_strava_activity(activity_id: str) -> dict:
    """Read your activity's title, private notes, description and visibility by numeric ID. Null indicates an unavailable field, never an empty value."""
    async with session.page() as page:
        await open_editor(page, activity_id)
        # A missing optional control must not erase the other fields. Writes
        # deliberately still require every requested control to be present.
        result = await read(page, ["title"])

        async def optional(key):
            try:
                return await asyncio.wait_for(read(page, [key]), timeout=4)
            except (asyncio.TimeoutError, BrowserError, RuntimeError):
                return {key: None}

        for part in await asyncio.gather(*(optional(k) for k in FIELDS if k != "title")):
            result.update(part)
        unavailable = [key for key, value in result.items() if value is None]
        if unavailable:
            result["unavailable_fields"] = unavailable
        return result


@mcp.tool()
async def update_strava_activity(
    activity_id: str, title: str | None = None, notes: str | None = None,
    visibility: Visibility | None = None, description: str | None = None,
) -> dict:
    """Save supplied fields only. Notes are private. Description is visible to viewers.
    Empty notes or description clears that field. Never retry an uncertain save automatically.
    """
    changes = {k: v for k, v in dict(title=title, notes=notes, description=description,
                                     visibility=visibility).items() if v is not None}
    if not changes or (title is not None and not title.strip()):
        raise ValueError("Supply changes and a nonblank title if specified")
    async with session.page() as page:
        await open_editor(page, activity_id)
        before = await read(page, changes)
        for key, value in changes.items():
            if before[key] == value:
                continue
            control = field(page, key)
            if key == "visibility":
                await visibility_control(page, value)
            else:
                await control.fill(value)
        if before == changes:
            return {"status": "unchanged", "activity_id": activity_id}
        if await read(page, changes) != changes:
            raise RuntimeError("Form validation failed before saving")
        save = page.locator("button.btn-save-activity")
        if not await save.count():
            save = page.get_by_role("button", name=re.compile(
                r"^(Save( changes| activity)?|Enregistrer( les modifications| l’activité)?|Sauvegarder)$", re.I))
        await save.wait_for(state="visible")
        try:
            await save.click()
            check = await page.context.new_page()
            for delay in (0.8, 2, 4):
                await asyncio.sleep(delay)
                await open_editor(check, activity_id)
                if await read(check, changes) == changes:
                    await check.close()
                    return {"status": "verified", "activity_id": activity_id, "fields": list(changes)}
        except Exception as exc:
            raise RuntimeError("Save uncertain. Check Strava before retrying.") from exc
        raise RuntimeError("Changes not confirmed. Check Strava before retrying.")


def main():
    mcp.run(transport="stdio")
