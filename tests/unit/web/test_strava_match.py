from unittest.mock import MagicMock, patch

from mcp_fitness.strava_match import garmin_sources, match
from strava_mcp.training import normalize
from .conftest import make_admin, mcp_call
from .test_garmin_and_mcp import _new_api_token


def activity(kind="resort_skiing"):
    return {"activityTypeDTO": {"typeKey": kind}, "activityName": "Sortie",
            "summaryDTO": {"startTimeLocal": "2026-01-03T08:30:00", "startTimeGMT": "2026-01-03T07:30:00",
                           "distance": 25000, "duration": 8000, "elapsedDuration": 10000}}


def test_search_by_day(client):
    make_admin(client)
    token = _new_api_token(client)
    garmin = MagicMock()
    garmin.get_activities_by_date.return_value = [{"activityId": 123}]
    garmin.get_activity.return_value = activity()
    log = {"pages_checked": 1, "activities": [normalize(dict(id=987, sport_type="AlpineSki",
            start_date="2026-01-03T07:30:00Z", distance_raw=25001, elapsed_time_raw=10001))]}
    with patch.object(client.app_state["pool"], "get_client", return_value=garmin), patch(
        "mcp_fitness.strava.request_worker", return_value=log
    ) as worker:
        result = mcp_call(client, token, "find_strava_activity", {"date": "2026-01-03"})
        assert "matched" in str(result) and "987" in str(result), result
        worker.assert_awaited_once_with("training", {"date": "2026-01-03"})
        garmin.get_activities_by_date.assert_called_once_with("2026-01-03", "2026-01-03")


def test_latest_multisport():
    g = MagicMock()
    g.get_activities.return_value = [{"activityId": 123}]
    g.get_activity.return_value = activity("multi_sport")
    def message(start, kind, distance):
        values = dict(start_time="2026-01-03T" + start, sport=kind, total_distance=distance)
        return {"fields": [{"name": k, "value": v} for k, v in values.items()]}
    messages = [message("07:30:00", "running", 940), message("07:35:00", "transition", 5),
                message("07:38:00", "running", 7000)]
    with patch("mcp_fitness.strava_match._parse_fit_messages", return_value={"messages":messages}):
        legs = garmin_sources(g, None, None, lambda name: None)[0]["legs"]
    assert [leg["session"] for leg in legs] == [1, 3]
    assert legs[1]["local"] == "2026-01-03T08:38:00"
    item = normalize(dict(id=44, type="Run", start_date_local="2026-01-03T08:38:02Z", distance=7004))
    assert match(legs[0], [item])["status"] == "not_found"
    assert match(legs[1], [item])["strava_id"] == "44"
    for other in ([item, dict(item, id="45")], [dict(item, distance=1400)], [dict(item, sport="Ride")]):
        assert match(legs[1], other)["strava_id"] is None
