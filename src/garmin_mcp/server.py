"""Garmin MCP server: lets Claude read the user's Garmin Connect data."""
from garmin_personal_api import (
    GarminPersonalApiClient,
    PersonalApiAuthenticator,
    resolve_api_key,
)
from mcp.server import MCPServer

mcp = MCPServer("garmin")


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


if __name__ == "__main__":
    mcp.run()  # talks to Claude over stdin/stdout