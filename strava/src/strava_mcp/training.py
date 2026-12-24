"""Read the signed-in athlete's training log, never global search results."""
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError, TimeoutError as BrowserTimeout

from . import BASE, EditorError, session


def number(row, *keys):
    for key in keys:
        value = row.get(key)
        if re.fullmatch(r"[0-9]+(?:[.][0-9]+)?", str(value)):
            return float(value)
    return None


def normalize(row):
    """Keep SI values only. Formatted miles/km and pace strings aren't metres."""
    identifier = str(row.get("id", ""))
    if not re.fullmatch(r"[1-9][0-9]{0,19}", identifier):
        return None
    stamps = {}
    for key, local in (("start_date", False), ("start_date_local", True),
                       ("start_date_raw", False), ("start_date_local_raw", True)):
        value = str(row.get(key) or "")
        try:
            if value.isdigit() and len(value) in (10, 13):
                dt = datetime.fromtimestamp(int(value) / (1000 if len(value) == 13 else 1), timezone.utc)
            elif "T" in value or re.search(r" \d\d:\d\d", value):
                dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            else:
                continue
        except (ValueError, OverflowError, OSError):
            continue
        if not local and dt.tzinfo:
            dt = dt.astimezone(timezone.utc)
        stamps.setdefault("local" if local else "utc", dt.replace(tzinfo=None).isoformat())
    if not stamps:
        return None
    return dict(id=identifier, title=str(row.get("name") or "")[:200],
                sport=row.get("sport_type") or row.get("type") or row.get("activity_type"),
                distance=number(row, "distance_raw", "distance"),
                elapsed=number(row, "elapsed_time_raw", "elapsed_time"),
                moving=number(row, "moving_time_raw", "moving_time"), **stamps)


def training_response(response):
    url = urlsplit(response.url)
    return (url.scheme == "https" and url.netloc == "www.strava.com"
            and url.path.rstrip("/") in ("/athlete/training_activities", "/athlete/training_activities.json"))


async def recent_activities(day=None, *, limit=10):
    """Observe responses already loaded by the training UI, paginating via its Next link."""
    target = date.fromisoformat(day) if day is not None else None
    results = {}
    pages_checked = 0
    async with session.page() as page:
        for index in range(6):
            try:
                async with page.expect_response(training_response, timeout=8000) as pending:
                    if index == 0:
                        await page.goto(BASE + "/athlete/training", wait_until="domcontentloaded", timeout=20000)
                        location = urlsplit(page.url)
                        if (location.path.startswith(("/login", "/session"))
                                or location.hostname == "accounts.google.com"):
                            raise EditorError("login_required")
                    else:
                        link = page.locator('a[rel="next"]:visible, .pagination .next:not(.disabled) a:visible, '
                                            'a.next_page:visible, button[aria-label="Next"]:enabled:visible')
                        if await link.count() != 1:
                            raise EditorError("pagination_unavailable")
                        await link.click(timeout=3000)
                response = await pending.value
            except EditorError as exc:
                if str(exc) == "pagination_unavailable":
                    break
                raise
            except BrowserTimeout as exc:
                raise EditorError("training_timeout") from exc
            except BrowserError as exc:
                raise EditorError("training_unavailable") from exc
            if response.status in (401, 403):
                raise EditorError("login_required")
            if not response.ok:
                raise EditorError("training_unavailable")
            try:
                data = await response.json()
            except (ValueError, BrowserError) as exc:
                raise EditorError("training_format") from exc
            rows = data.get("models", data.get("activities")) if isinstance(data, dict) else data
            if not isinstance(rows, list):
                raise EditorError("training_format")
            pages_checked += 1
            if not rows:
                break
            activities = [item for row in rows if isinstance(row, dict) and (item := normalize(row))]
            if not activities:
                raise EditorError("training_format")
            if target is None:
                for item in activities:
                    results.setdefault(item["id"], item)
                if len(results) >= limit:
                    break
                continue
            days = []
            for item in activities:
                start = date.fromisoformat((item.get("local") or item["utc"])[:10])
                days.append(start)
                if abs(start - target) <= timedelta(days=1):
                    results[item["id"]] = item
            if min(days) < target - timedelta(days=1) or index == 5:
                break
            await page.wait_for_timeout(250)
    activities = list(results.values())
    if target is None:
        activities.sort(key=lambda item: item.get("utc") or item["local"], reverse=True)
        activities = [dict(item, url=f"{BASE}/activities/{item['id']}") for item in activities[:limit]]
    return {"activities": activities, "pages_checked": pages_checked}
