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


@mcp.tool()
def list_dives(max_minutes: float | None = None) -> list[dict]:
    """List the user's single-gas scuba dives from Garmin Connect, newest first.

    Set max_minutes to only return dives shorter than that.
    Returns activity_id, local start time, duration in minutes, max depth in metres,
    and the GPS point (lat, lon) where the watch got a fix, or None if it had none.
    """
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

    result = []
    for d in dives:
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


if __name__ == "__main__":
    mcp.run()  # talks to Claude over stdin/stdout