"""Read-only Strava tools (live API calls, nothing is stored)."""

from __future__ import annotations

import datetime as dt
import json

import anyio
from mcp.types import ToolAnnotations

from .i18n import _
from .strava import StravaError, StravaService

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
DEFAULT_STREAMS = "time,distance,heartrate,altitude,velocity_smooth,cadence,watts"


def _epoch(day: str | None, end: bool = False):
    if not day:
        return None
    d = dt.datetime.strptime(day.strip(), "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    return int((d + dt.timedelta(days=1 if end else 0)).timestamp())


def _downsample(values: list, limit: int) -> list:
    if limit <= 0 or len(values) <= limit:
        return values
    step = len(values) / limit
    return [values[int(i * step)] for i in range(limit)]


def register(fastmcp, service: StravaService, current_user_id) -> None:
    async def call(path: str, params: dict | None = None, post=None):
        user_id = current_user_id()
        if user_id is None:
            return _("Unauthenticated MCP request.")
        try:
            data = await anyio.to_thread.run_sync(lambda: service.get(user_id, path, params))
            if post:
                data = post(data)
        except StravaError as exc:
            return str(exc)
        return json.dumps(data, ensure_ascii=False)

    def tool(name):
        return fastmcp.tool(name=name, annotations=READ_ONLY, structured_output=False)

    @tool("strava_get_athlete")
    async def strava_get_athlete() -> str:
        """Strava: profile of the connected athlete (name, location, weight, FTP, bikes and shoes)."""
        return await call("/athlete")

    @tool("strava_get_athlete_stats")
    async def strava_get_athlete_stats() -> str:
        """Strava: totals for the connected athlete (recent, year-to-date and all-time runs, rides, swims)."""
        user_id = current_user_id()
        athlete_id = service.athlete_id(user_id) if user_id is not None else None
        if athlete_id is None:
            return _("No Strava account is connected for this user. Connect it from {url}/strava").format(
                url=service.s.public_url
            )
        return await call(f"/athletes/{athlete_id}/stats")

    @tool("strava_list_activities")
    async def strava_list_activities(
        after: str | None = None, before: str | None = None, page: int = 1, per_page: int = 30
    ) -> str:
        """Strava: list the connected athlete's activities, newest first.

        Args:
            after: Only activities on or after this date (YYYY-MM-DD)
            before: Only activities on or before this date (YYYY-MM-DD)
            page: Page number, starting at 1
            per_page: Activities per page (1-100, default 30)
        """
        try:
            params = {"page": max(1, int(page)), "per_page": min(100, max(1, int(per_page)))}
            for key, value, end in (("after", after, False), ("before", before, True)):
                if value:
                    params[key] = _epoch(value, end)
        except ValueError:
            return _("Dates must use the YYYY-MM-DD format.")
        return await call("/athlete/activities", params)

    @tool("strava_get_activity")
    async def strava_get_activity(activity_id: int, include_all_efforts: bool = False) -> str:
        """Strava: full details of one activity (distance, time, pace, elevation, splits, segment efforts, gear).

        Args:
            activity_id: Strava activity ID
            include_all_efforts: Include every segment effort (can be long)
        """
        return await call(f"/activities/{int(activity_id)}", {"include_all_efforts": str(bool(include_all_efforts)).lower()})

    @tool("strava_get_activity_laps")
    async def strava_get_activity_laps(activity_id: int) -> str:
        """Strava: laps of an activity.

        Args:
            activity_id: Strava activity ID
        """
        return await call(f"/activities/{int(activity_id)}/laps")

    @tool("strava_get_activity_zones")
    async def strava_get_activity_zones(activity_id: int) -> str:
        """Strava: time spent in each heart-rate / power zone for an activity.

        Args:
            activity_id: Strava activity ID
        """
        return await call(f"/activities/{int(activity_id)}/zones")

    @tool("strava_get_activity_streams")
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
        limit = int(max_points)

        def shrink(data):
            if isinstance(data, dict):
                for stream in data.values():
                    if isinstance(stream, dict) and isinstance(stream.get("data"), list):
                        stream["original_size"] = len(stream["data"])
                        stream["data"] = _downsample(stream["data"], limit)
            return data

        clean = ",".join(k.strip() for k in keys.split(",") if k.strip())
        return await call(
            f"/activities/{int(activity_id)}/streams", {"keys": clean, "key_by_type": "true"}, post=shrink
        )

    @tool("strava_get_gear")
    async def strava_get_gear(gear_id: str) -> str:
        """Strava: a bike or pair of shoes (name, brand, total distance).

        Args:
            gear_id: Gear ID such as b123456 (bike) or g123456 (shoes), found in activities
        """
        return await call(f"/gear/{str(gear_id).strip()}")

    write = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)
    visibilities = ("everyone", "followers_only", "only_me")

    @fastmcp.tool(name="strava_update_activity", annotations=write, structured_output=False)
    async def strava_update_activity(
        activity_id: int,
        name: str | None = None,
        description: str | None = None,
        append_description: bool = False,
        visibility: str | None = None,
        hide_from_home: bool | None = None,
    ) -> str:
        """Strava: rename an activity, set or append its notes (description), change its visibility.

        Only the fields you pass are changed. Strava applies the update then returns the
        activity: the answer lists any field Strava did not apply (visibility changes are not
        part of Strava's documented API, so check "not_applied").

        Args:
            activity_id: Strava activity ID
            name: New title
            description: New notes text (replaces the current notes unless append_description is true)
            append_description: Add the text after the existing notes instead of replacing them
            visibility: everyone, followers_only or only_me
            hide_from_home: Hide the activity from the home feed (true / false)
        """
        user_id = current_user_id()
        if user_id is None:
            return _("Unauthenticated MCP request.")
        if visibility is not None and visibility not in visibilities:
            return _("visibility must be one of: everyone, followers_only, only_me.")
        if name is None and description is None and visibility is None and hide_from_home is None:
            return _("Nothing to change: pass name, description, visibility or hide_from_home.")
        aid = int(activity_id)

        def run():
            body = {}
            if name is not None:
                body["name"] = name
            if description is not None:
                text = description
                if append_description:
                    current = (service.get(user_id, f"/activities/{aid}") or {}).get("description") or ""
                    text = f"{current}\n\n{description}" if current else description
                body["description"] = text
            if visibility is not None:
                body["visibility"] = visibility
            if hide_from_home is not None:
                body["hide_from_home"] = str(bool(hide_from_home)).lower()
            result = service.put(user_id, f"/activities/{aid}", body) or {}
            applied, ignored = {}, []
            for key, wanted in body.items():
                got = result.get(key)
                expected = wanted == "true" if key == "hide_from_home" else wanted
                if key == "hide_from_home" and got is None:
                    applied[key] = expected  # not echoed back by Strava: assume applied
                elif got == expected:
                    applied[key] = got
                else:
                    ignored.append(key)
            return {"activity_id": aid, "applied": applied, "not_applied": ignored}

        try:
            data = await anyio.to_thread.run_sync(run)
        except StravaError as exc:
            return str(exc)
        return json.dumps(data, ensure_ascii=False)
