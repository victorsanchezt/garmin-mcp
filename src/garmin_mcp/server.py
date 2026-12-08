"""Garmin MCP server: lets Claude read the user's Garmin Connect data.

This file is only the MCP layer: which tools and resources to offer.
Fetching is done by official.py (Garmin's Personal API) and unofficial.py (garminconnect).
"""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError

from garmin_mcp import official, unofficial

mcp = MCPServer("garmin")


@mcp.tool()
def list_dives(max_minutes: float | None = None) -> list[dict]:
    """List the user's single-gas scuba dives from Garmin Connect, newest first.

    Set max_minutes to only return dives shorter than that.
    Returns activity_id, local start time, duration in minutes, max depth in metres,
    and the GPS point (lat, lon) where the watch got a fix, or None if it had none.
    """
    result = []
    for d in official.fetch_dives():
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

    result = {
        "activity_id": match["activity_id"],
        "start_local": match["start_local"],
        "minutes": match["minutes"],
        "max_depth_m": match["max_depth_m"],
        "avg_depth_m": None,
        "coldest_water_c": None,
        "profile_step_seconds": unofficial.TRACE_STEP_SECONDS,
        "depth_profile": None,  # [[seconds, depth_m], ...]
    }  # no GPS here on purpose
    try:
        profile, coldest = unofficial.depth_trace(activity_id)
    except Exception as e:  # unofficial API down or tokens expired: still return the official fields
        result["note"] = f"Depth profile unavailable from the unofficial garminconnect API: {e}"
        return result
    result["depth_profile"] = profile
    result["coldest_water_c"] = coldest
    if profile:
        result["avg_depth_m"] = round(sum(p[1] for p in profile) / len(profile), 1)
    return result


if __name__ == "__main__":
    mcp.run()  # talks to Claude over stdin/stdout
