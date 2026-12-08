"""Garmin MCP server: lets Claude read the user's Garmin Connect data."""
from garmin_personal_api import (
    GarminPersonalApiClient,
    PersonalApiAuthenticator,
    resolve_api_key,
)
from garminconnect import Garmin
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError

mcp = MCPServer("garmin")

TOKEN_DIR = "~/.garminconnect"  # saved by scripts/login_garminconnect.py; the depth trace is only in this API
TRACE_STEP_SECONDS = 15  # one depth point per 15 s keeps an hour-long dive to ~240 points


def _client() -> GarminPersonalApiClient:
    """Swap the API key for an access token and return a Garmin client."""
    with PersonalApiAuthenticator() as auth:
        token = auth.obtain_token(resolve_api_key())
    return GarminPersonalApiClient(token.access_token)


def _fetch_dives() -> list[dict]:
    """Every single-gas scuba dive in Garmin Connect, newest first, as Garmin sends them."""
    dives = []
    with _client() as client:
        start = 0
        while True:
            page = client.search_activities(
                start=start,
                limit=100,
                activity_type="diving",
                activity_sub_type="single_gas_diving",
            )
            if not page:
                break
            dives.extend(page)
            start += 100
    return dives


@mcp.tool()
def list_dives(max_minutes: float | None = None) -> list[dict]:
    """List the user's single-gas scuba dives from Garmin Connect, newest first.

    Set max_minutes to only return dives shorter than that.
    Returns activity_id, local start time, duration in minutes, max depth in metres,
    and the GPS point (lat, lon) where the watch got a fix, or None if it had none.
    """
    result = []
    for d in _fetch_dives():
        minutes = (d.get("duration") or 0) / 60
        if max_minutes is not None and minutes >= max_minutes:
            continue
        result.append({
            "activity_id": d["activityId"],
            "start_local": d["startTimeLocal"],
            "minutes": round(minutes, 1),
            "max_depth_m": round((d.get("maxDepth") or 0) / 100, 1),
            # Dives often only have a fix after surfacing, so fall back to the end point.
            "lat": d.get("startLatitude") or d.get("endLatitude"),
            "lon": d.get("startLongitude") or d.get("endLongitude"),
        })
    return result


@mcp.resource(
    "dives://summary",
    name="dive_summary",
    title="Dive log summary",
    description="Totals across all dives: count, time underwater, deepest, longest, first and last.",
    mime_type="application/json",
)
def dive_summary() -> dict:
    """A resource is read-only data at an address. The app or a prompt attaches it; Claude doesn't call it."""
    dives = list_dives()  # reuse the tool's cleaned-up fields
    if not dives:
        return {"dives": 0}
    deepest = max(dives, key=lambda d: d["max_depth_m"])
    longest = max(dives, key=lambda d: d["minutes"])
    return {
        "dives": len(dives),
        "total_hours_underwater": round(sum(d["minutes"] for d in dives) / 60, 1),
        "deepest": {"max_depth_m": deepest["max_depth_m"], "date": deepest["start_local"][:10]},
        "longest": {"minutes": longest["minutes"], "date": longest["start_local"][:10]},
        "first_dive": dives[-1]["start_local"][:10],
        "last_dive": dives[0]["start_local"][:10],
    }  # no GPS here on purpose


# One function, two doors: the resource is attached by you or a prompt (deterministic),
# the tool is called by Claude when it decides it needs a dive.
@mcp.resource(
    "dives://{activity_id}",
    name="dive",
    title="One dive",
    description="One dive by its activity_id: date, duration, max and average depth, coldest water, depth profile.",
    mime_type="application/json",
)
def dive(activity_id: str) -> dict:
    """A resource template: {activity_id} in the URI arrives here as an argument, so one function covers every dive."""
    return _dive_details(activity_id)


@mcp.tool()
def get_dive(activity_id: int) -> dict:
    """Get one dive's details by activity_id (from list_dives): date, duration in minutes,
    max and average depth in metres, coldest water temperature, and the depth profile
    as [seconds, depth_m] pairs every 15 seconds. No GPS.
    """
    return _dive_details(str(activity_id))


def _dive_details(activity_id: str) -> dict:
    """One dive's curated data. Shared by the dives://{activity_id} resource and the get_dive tool."""
    match = next((d for d in list_dives() if str(d["activity_id"]) == activity_id), None)
    if match is None:
        raise ResourceNotFoundError(f"No dive with activity_id {activity_id}. Use list_dives to find one.")

    garmin = Garmin()
    garmin.login(TOKEN_DIR)  # reuses saved tokens, no password
    details = garmin.get_activity_details(activity_id, maxchart=5000)
    # Garmin sends a table: metricDescriptors names the columns, each row holds a list of numbers.
    col = {m["key"]: m["metricsIndex"] for m in details.get("metricDescriptors", [])}
    buckets: dict[int, list[float]] = {}
    temps = []
    if "directDepth" in col and "sumDuration" in col:
        for row in details.get("activityDetailMetrics", []):
            m = row["metrics"]
            t, depth = m[col["sumDuration"]], m[col["directDepth"]]
            if t is None or depth is None:
                continue
            buckets.setdefault(int(t // TRACE_STEP_SECONDS), []).append(depth)
            temp = m[col["directAirTemperature"]] if "directAirTemperature" in col else None
            if temp is not None and depth > 3:  # below 3 m the sensor reads the water, not your wrist
                temps.append(temp)
    profile = [[b * TRACE_STEP_SECONDS, round(sum(v) / len(v), 1)] for b, v in sorted(buckets.items())]

    return {
        "activity_id": match["activity_id"],
        "start_local": match["start_local"],
        "minutes": match["minutes"],
        "max_depth_m": match["max_depth_m"],
        "avg_depth_m": round(sum(p[1] for p in profile) / len(profile), 1) if profile else None,
        "coldest_water_c": min(temps) if temps else None,
        "profile_step_seconds": TRACE_STEP_SECONDS,
        "depth_profile": profile,  # [[seconds, depth_m], ...]
    }  # no GPS here on purpose


# One function, two doors: the resource is attached by you or a prompt (deterministic),
# the tool is called by Claude when it decides it needs a dive.
@mcp.resource(
    "dives://{activity_id}",
    name="dive",
    title="One dive",
    description="One dive by its activity_id: date, duration, max and average depth, coldest water, depth profile.",
    mime_type="application/json",
)
def dive(activity_id: str) -> dict:
    """A resource template: {activity_id} in the URI arrives here as an argument, so one function covers every dive."""
    return _dive_details(activity_id)


@mcp.tool()
def get_dive(activity_id: int) -> dict:
    """Get one dive's details by activity_id (from list_dives): date, duration in minutes,
    max and average depth in metres, coldest water temperature, and the depth profile
    as [seconds, depth_m] pairs every 15 seconds. No GPS.
    """
    return _dive_details(str(activity_id))


if __name__ == "__main__":
    mcp.run()  # talks to Claude over stdin/stdout