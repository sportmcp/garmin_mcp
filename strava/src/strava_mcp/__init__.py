"""Single-user Strava editor over local MCP stdio."""
import asyncio
import os
import re
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from playwright.async_api import async_playwright
from playwright.sync_api import sync_playwright

BASE = "https://www.strava.com"
Visibility = Literal["everyone", "followers", "only_me"]
FIELDS = {
    "title": ('input[name="activity[name]"], input#activity_name', "Title|Titre"),
    "notes": ('textarea[name="activity[private_note]"], textarea#activity_private_note',
              "Private notes?|Notes? privées?"),
    "description": ('textarea[name="activity[description]"], textarea#activity_description',
                    "Description"),
    "visibility": ('select[name="activity[visibility]"], select#activity_visibility',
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
    response = await page.goto(BASE + path, wait_until="domcontentloaded")
    url = urlsplit(page.url)
    if url.path.startswith(("/login", "/session")) or url.hostname == "accounts.google.com":
        raise RuntimeError("Session expired. Stop strava-mcp and run strava-login.")
    if (not response or not response.ok or url.scheme != "https"
            or url.netloc != "www.strava.com" or url.path.rstrip("/") != path):
        raise RuntimeError("Cannot open this activity for editing")
    await field(page, "title").wait_for(state="visible")


def field(page, key):
    selector, label = FIELDS[key]
    return page.locator(selector).or_(page.get_by_label(re.compile(f"^({label})$", re.I)))


async def visibility_control(page, target=None):
    control = field(page, "visibility")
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


@mcp.tool()
async def get_strava_activity(activity_id: str) -> dict:
    """Read your activity's title, private notes, description and visibility by numeric ID."""
    async with session.page() as page:
        await open_editor(page, activity_id)
        return await read(page, FIELDS)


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
