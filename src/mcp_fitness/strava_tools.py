"""Strava tools backed by stravalib (live calls, nothing is stored)."""

from __future__ import annotations

import datetime as dt
import itertools
import json

import anyio
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from .i18n import _
from .strava import StravaError, StravaService

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)
STREAM_TYPES = [
    "time", "distance", "latlng", "altitude", "velocity_smooth",
    "heartrate", "cadence", "watts", "temp", "moving", "grade_smooth",
]
DEFAULT_STREAMS = "time,distance,heartrate,altitude,velocity_smooth,cadence,watts"


def plain(value):
    """JSON-ready form of a stravalib model / list / dict (None fields dropped)."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_none=True)
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def _day(value: str | None, end: bool = False):
    if not value:
        return None
    d = dt.datetime.strptime(value.strip(), "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    return d + dt.timedelta(days=1) if end else d


def _downsample(values: list, limit: int) -> list:
    if limit <= 0 or len(values) <= limit:
        return values
    step = len(values) / limit
    return [values[int(i * step)] for i in range(limit)]


def register(fastmcp, service: StravaService, current_user_id) -> None:
    async def run(fn):
        """Run fn(client) off the event loop for the current user; always returns text."""
        user_id = current_user_id()
        if user_id is None:
            return _("Unauthenticated MCP request.")
        try:
            data = await anyio.to_thread.run_sync(lambda: service.call(user_id, fn))
        except StravaError as exc:
            return str(exc)
        return json.dumps(plain(data), ensure_ascii=False)

    def read_tool(name):
        return fastmcp.tool(name=name, annotations=READ_ONLY, structured_output=False)

    @read_tool("strava_get_athlete")
    async def strava_get_athlete() -> str:
        """Strava: profile of the connected athlete (name, location, weight, FTP, bikes and shoes)."""
        return await run(lambda c: c.get_athlete())

    @read_tool("strava_get_athlete_stats")
    async def strava_get_athlete_stats() -> str:
        """Strava: totals for the connected athlete (recent, year-to-date and all-time runs, rides, swims)."""
        return await run(lambda c: c.get_athlete_stats())

    @read_tool("strava_list_activities")
    async def strava_list_activities(
        after: str | None = None, before: str | None = None, limit: int = 30
    ) -> str:
        """Strava: list the connected athlete's activities, newest first.

        Args:
            after: Only activities on or after this date (YYYY-MM-DD)
            before: Only activities on or before this date (YYYY-MM-DD)
            limit: Maximum number of activities returned (1-200, default 30)
        """
        try:
            start, stop = _day(after), _day(before, end=True)
        except ValueError:
            return _("Dates must use the YYYY-MM-DD format.")
        count = min(200, max(1, int(limit)))
        return await run(
            lambda c: list(itertools.islice(c.get_activities(after=start, before=stop, limit=count), count))
        )

    @read_tool("strava_get_activity")
    async def strava_get_activity(activity_id: int, include_all_efforts: bool = False) -> str:
        """Strava: full details of one activity (distance, time, pace, elevation, splits, segment efforts, gear).

        Args:
            activity_id: Strava activity ID
            include_all_efforts: Include every segment effort (can be long)
        """
        return await run(lambda c: c.get_activity(int(activity_id), include_all_efforts=bool(include_all_efforts)))

    @read_tool("strava_get_activity_laps")
    async def strava_get_activity_laps(activity_id: int) -> str:
        """Strava: laps of an activity.

        Args:
            activity_id: Strava activity ID
        """
        return await run(lambda c: list(c.get_activity_laps(int(activity_id))))

    @read_tool("strava_get_activity_zones")
    async def strava_get_activity_zones(activity_id: int) -> str:
        """Strava: time spent in each heart-rate / power zone for an activity.

        Args:
            activity_id: Strava activity ID
        """
        return await run(lambda c: c.get_activity_zones(int(activity_id)))

    @read_tool("strava_get_activity_streams")
    async def strava_get_activity_streams(
        activity_id: int, keys: str = DEFAULT_STREAMS, max_points: int = 500
    ) -> str:
        """Strava: time series of an activity (heart rate, altitude, speed, cadence, power, GPS).

        Args:
            activity_id: Strava activity ID
            keys: Comma-separated streams: time, distance, latlng, altitude, velocity_smooth,
                heartrate, cadence, watts, temp, moving, grade_smooth
            max_points: Maximum points returned per stream (evenly sampled, default 500)
        """
        wanted = [k.strip() for k in keys.split(",") if k.strip() in STREAM_TYPES]
        if not wanted:
            return _("keys must list at least one stream: {streams}").format(streams=", ".join(STREAM_TYPES))
        limit = int(max_points)

        def fetch(c):
            out = {}
            for kind, stream in c.get_activity_streams(int(activity_id), types=wanted).items():
                data = list(stream.data or [])
                out[kind] = {"original_size": len(data), "data": _downsample(data, limit)}
            return out

        return await run(fetch)

    @read_tool("strava_get_gear")
    async def strava_get_gear(gear_id: str) -> str:
        """Strava: a bike or pair of shoes (name, brand, total distance).

        Args:
            gear_id: Gear ID such as b123456 (bike) or g123456 (shoes), found in activities
        """
        return await run(lambda c: c.get_gear(str(gear_id).strip()))

    @fastmcp.tool(name="strava_update_activity", annotations=WRITE, structured_output=False)
    async def strava_update_activity(
        activity_id: int,
        name: str | None = None,
        description: str | None = None,
        append_description: bool = False,
        hide_from_home: bool | None = None,
    ) -> str:
        """Strava: rename an activity, set or append its notes (description), or hide it from the home feed.

        Only the fields you pass are changed. Strava's API cannot change an activity's
        visibility (everyone / followers / only me): that must be done in the Strava app.

        Args:
            activity_id: Strava activity ID
            name: New title
            description: New notes text (replaces the current notes unless append_description is true)
            append_description: Add the text after the existing notes instead of replacing them
            hide_from_home: Hide the activity from the home and club feeds (true / false)
        """
        if name is None and description is None and hide_from_home is None:
            return _("Nothing to change: pass name, description or hide_from_home.")
        aid = int(activity_id)

        def update(c):
            text = description
            if description is not None and append_description:
                current = c.get_activity(aid).description or ""
                text = f"{current}\n\n{description}" if current else description
            done = c.update_activity(aid, name=name, description=text, hide_from_home=hide_from_home)
            return {
                "activity_id": aid,
                "name": done.name,
                "description": done.description,
                "hide_from_home": done.hide_from_home,
            }

        return await run(update)
