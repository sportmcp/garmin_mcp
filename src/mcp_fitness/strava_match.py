"""Conservative, read-only matching of Garmin activities and individual FIT sessions."""
from datetime import date, datetime, timezone

from garminconnect import Garmin
from garmin_mcp.activity_analysis import _parse_fit_messages

SPORTS = {
    "run": ("run", "running", "trailrun", "trailrunning", "treadmillrunning", "virtualrun", "trackrunning"),
    "ride": ("ride", "cycling", "roadbiking", "mountainbiking", "mountainbikeride", "gravelride",
             "indoorcycling", "virtualride", "gravelcycling"),
    "swim": ("swim", "swimming", "lapswimming", "openwaterswimming"),
    "ski": ("resortskiing", "alpineski", "alpineskiing", "downhillskiing"),
    "nordic": ("nordicski", "crosscountryskiing", "crosscountryskating", "crosscountryclassicskiing"),
    "walk": ("walk", "walking"), "hike": ("hike", "hiking"),
    "workout": ("training", "workout", "weighttraining", "strengthtraining", "cardio", "fitnessequipment"),
    "skate": ("iceskate", "skatingws", "skating"),
}


def sport(value):
    key = str(value or "").lower().replace("_", "").replace(" ", "").replace("-", "")
    return next((name for name, aliases in SPORTS.items() if key in aliases), key)


def stamp(raw):
    dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def garmin_sources(client, activity_id, day, require):
    if activity_id is not None and day:
        raise ValueError("Choose a Garmin ID or a date, not both.")
    require("get_activity")
    if activity_id is not None:
        ids = [int(activity_id)]
    elif day:
        day = date.fromisoformat(day).isoformat()
        require("get_activities_by_date")
        ids = [row["activityId"] for row in client.get_activities_by_date(day, day)]
    else:
        require("get_activities")
        ids = [row["activityId"] for row in client.get_activities(0, 1)]
    if len(ids) > 12:
        raise ValueError("Too many activities. Choose a Garmin ID.")
    sources = []
    for identifier in ids:
        activity = client.get_activity(identifier)
        summary = activity["summaryDTO"]
        kind = activity["activityTypeDTO"]["typeKey"]
        local, utc = stamp(summary["startTimeLocal"]), stamp(summary["startTimeGMT"])
        legs = []
        if kind in ("multi_sport", "multisport", "triathlon", "duathlon", "brick"):
            require("get_activity_fit_messages")
            raw = client.download_activity(identifier, dl_fmt=Garmin.ActivityDownloadFormat.ORIGINAL)
            messages = _parse_fit_messages(bytes(raw), message_types=["session"])["messages"]
            for index, msg in enumerate(messages, 1):
                values = {f["name"]: f["value"] for f in msg["fields"]}
                if values.get("sport") == "transition":
                    continue
                start = stamp(values["start_time"])
                legs.append(dict(session=index, sport=values.get("sport"), utc=start.isoformat(),
                                 local=(start + (local - utc)).isoformat(), distance=values.get("total_distance"),
                                 elapsed=values.get("total_elapsed_time"), timer=values.get("total_timer_time")))
            if not legs:
                raise ValueError("No Garmin FIT sessions found.")
        else:
            legs.append(dict(session=1, sport=kind, utc=utc.isoformat(), local=local.isoformat(),
                             distance=summary.get("distance"), elapsed=summary.get("elapsedDuration"),
                             timer=summary.get("duration")))
        sources.append(dict(garmin_id=str(identifier), name=activity.get("activityName"), legs=legs))
    return sources


def match(leg, activities):
    candidates = []
    for item in activities:
        if not leg["sport"] or sport(leg["sport"]) != sport(item["sport"]):
            continue
        clock = "utc" if item.get("utc") else "local"
        delta = abs((stamp(leg[clock]) - stamp(item[clock])).total_seconds())
        if delta > 120:
            continue
        distance = leg["distance"]
        meters = abs(distance - item["distance"]) if distance and item.get("distance") is not None else None
        seconds = None
        for key, source in (("elapsed", "elapsed"), ("moving", "timer")):
            if item.get(key) and leg.get(source):
                seconds = abs(item[key] - leg[source])
                break
        similar_distance = meters is not None and meters <= max(50, distance * .05)
        similar_time = seconds is not None and seconds <= max(20, (leg.get("elapsed") or leg["timer"]) * .05)
        strong = (delta <= 10 and (similar_distance or similar_time)
                  and (meters is None or similar_distance) and (seconds is None or similar_time))
        candidates.append(dict(strava_id=item["id"], title=item["title"], start_delta_s=delta,
                               distance_delta_m=meters, duration_delta_s=seconds, strong=strong))
    unique = len(candidates) == 1 and candidates[0]["strong"]
    return dict(status="matched" if unique else "review" if candidates else "not_found",
                strava_id=candidates[0]["strava_id"] if unique else None, candidates=candidates)
