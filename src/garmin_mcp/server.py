"""Garmin MCP server: lets Claude read the user's Garmin Connect data.

This file is only the MCP layer: which tools, resources and prompts to offer.
Fetching is done by official.py (Garmin's Personal API) and unofficial.py (garminconnect).
"""
import json
import os
import statistics
from datetime import datetime, timedelta
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError
from mcp.server.mcpserver.prompts.base import UserMessage
from mcp_types import EmbeddedResource, TextResourceContents
from pydantic import Field

from garmin_mcp import auth, official, unofficial

# Hosted (--http with PUBLIC_URL set, e.g. on Cloud Run): require sign-in. See auth.py.
# Locally over stdio, or --http without PUBLIC_URL, there's no sign-in: only your own machine can reach it.
_auth_kwargs, _auth_routes = auth.setup(os.environ["PUBLIC_URL"]) if os.environ.get("PUBLIC_URL") else ({}, [])
mcp = MCPServer("garmin", **_auth_kwargs)
for _path, _methods, _handler in _auth_routes:
    mcp.custom_route(_path, methods=_methods)(_handler)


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
    description="Totals across all dives: count, time underwater, deepest, longest, first and last, usual safety stop.",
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
        "safety_stops": _safety_stop_summary(dives),
    }  # no GPS here on purpose


def _safety_stop_summary(dives: list[dict]) -> dict:
    """Your usual safety-stop steadiness, recomputed on every read so a new dive counts straight away.

    Needs every dive's depth trace: the first read downloads them all (slow), later reads use the cache.
    """
    try:
        stops = [s for d in dives if (s := unofficial.dive_metrics(str(d["activity_id"]))["safety_stop"])]
    except Exception as e:
        return {"note": f"Unavailable from the unofficial garminconnect API: {e}"}
    if not stops:
        return {"dives_with_stop": 0}
    sds = [s["fluctuation_sd_m"] for s in stops]
    return {
        "dives_with_stop": len(stops),
        "mean_fluctuation_sd_m": round(statistics.fmean(sds), 2),
        "spread_of_fluctuation_sd_m": round(statistics.pstdev(sds), 2),  # how much that varies dive to dive
        "mean_duration_s": round(statistics.fmean(s["duration_s"] for s in stops)),
        "mean_depth_m": round(statistics.fmean(s["mean_depth_m"] for s in stops), 2),
    }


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
    max and average depth in metres, coldest water temperature, surface interval since the
    previous dive, safety stop (start, duration, mean depth, fluctuation as the standard
    deviation of depth: lower is steadier), max ascent rate in m/min, minimum no-decompression
    limit in minutes, and the depth profile as [seconds, depth_m] pairs every 15 seconds. No GPS.
    """
    return _dive_details(str(activity_id))


def _dive_details(activity_id: str) -> dict:
    """One dive's curated data. Shared by the dives://{activity_id} resource, the get_dive tool and debrief_dive."""
    dives = list_dives()  # newest first
    i = next((i for i, d in enumerate(dives) if str(d["activity_id"]) == activity_id), None)
    if i is None:
        raise ResourceNotFoundError(f"No dive with activity_id {activity_id}. Use list_dives to find one.")
    match = dives[i]

    result = {
        "activity_id": match["activity_id"],
        "start_local": match["start_local"],
        "minutes": match["minutes"],
        "max_depth_m": match["max_depth_m"],
        "surface_interval_min": _surface_interval_min(match, dives[i + 1] if i + 1 < len(dives) else None),
        "avg_depth_m": None,
        "coldest_water_c": None,
        "safety_stop": None,  # {start_s, duration_s, mean_depth_m, fluctuation_sd_m}
        "max_ascent_rate_m_min": None,
        "min_ndl_min": None,
        "profile_step_seconds": unofficial.TRACE_STEP_SECONDS,
        "depth_profile": None,  # [[seconds, depth_m], ...]
    }  # no GPS here on purpose
    try:
        metrics = unofficial.dive_metrics(activity_id)
    except Exception as e:  # unofficial API down or tokens expired: still return the official fields
        result["note"] = f"Depth data unavailable from the unofficial garminconnect API: {e}"
        return result
    for key in ("depth_profile", "coldest_water_c", "safety_stop", "max_ascent_rate_m_min", "min_ndl_min"):
        result[key] = metrics[key]
    profile = metrics["depth_profile"]
    if profile:
        result["avg_depth_m"] = round(sum(p[1] for p in profile) / len(profile), 1)
    return result


def _surface_interval_min(dive: dict, previous: dict | None) -> float | None:
    """Minutes between the previous dive's end and this one's start. None if over 24 h (not a repeat dive)."""
    if previous is None:
        return None
    start = datetime.fromisoformat(dive["start_local"])
    previous_end = datetime.fromisoformat(previous["start_local"]) + timedelta(minutes=previous["minutes"])
    minutes = (start - previous_end).total_seconds() / 60
    return round(minutes) if 0 <= minutes <= 24 * 60 else None



def _embed(uri: str, data: dict) -> EmbeddedResource:
    """Wrap a resource's data so a prompt can carry it inside a message, like an attached file."""
    return EmbeddedResource(
        type="resource",
        resource=TextResourceContents(uri=uri, mime_type="application/json", text=json.dumps(data, indent=2)),
    )


@mcp.prompt(title="Review my dive log")
def review_dive_log(
    year: Annotated[str | None, Field(description="Only review dives from this year, e.g. 2026")] = None,
) -> list[UserMessage]:
    """Review my diving: trends in depth, duration and how often I dive. Optionally for one year."""
    # A prompt is a ready-made request the user picks (often from a slash menu). It can't call tools,
    # but it can carry resources: here the summary goes in first, so Claude starts with the big picture.
    scope = f"my dives in {year}" if year else "all my dives"
    return [
        UserMessage(_embed("dives://summary", dive_summary())),
        UserMessage(
            f"Review {scope}. The summary above has my totals. Use list_dives for the dive-by-dive data"
            + (f" and keep only dives from {year}" if year else "")
            + ". Look for trends in max depth, duration and how often I dive, call out anything unusual"
            " (like very short dives that may be test recordings), and finish with two or three"
            " concrete suggestions for my next dive trip. Keep it short and use metres and minutes."
        ),
    ]


@mcp.prompt(title="Debrief a dive")
def debrief_dive(
    activity_id: Annotated[str, Field(description="The dive's activity_id, from list_dives")],
) -> list[UserMessage]:
    """Debrief one dive from its depth profile: descent, bottom phase, ascent and safety stop."""
    # Same function as the dives://{activity_id} resource and the get_dive tool, embedded so Claude
    # starts with this exact dive and doesn't have to go looking for it.
    return [
        UserMessage(_embed(f"dives://{activity_id}", _dive_details(activity_id))),
        UserMessage(_embed("dives://summary", dive_summary())),  # my usual safety stop, to compare against
        UserMessage(
            "Debrief the first dive above like a dive buddy reviewing my computer afterwards."
            " Using the depth profile (seconds, metres), describe the descent, the bottom phase and the ascent. Was the ascent"
            " controlled (ascent rate)? Did I do a safety stop around 5 m for about 3 minutes, and was it"
            " steadier or shakier than my usual one (safety_stops in the summary above)?"
            " Compare its depth and length with my other dives if list_dives helps."
            " If the profile is missing, say so and debrief from the summary fields. Keep it short and use metres and minutes."
        ),
    ]

def main() -> None:
    """Start the server. Default: stdio, for Claude Desktop. With --http: a web server, for a hosted connector.

    stdio  = the app starts this program and talks through its input and output (one user, one machine).
    --http = this program listens on a port and answers web requests at /mcp (any client that can reach it).
    """
    import argparse

    parser = argparse.ArgumentParser(description="Garmin MCP server")
    parser.add_argument("--http", action="store_true", help="serve streamable HTTP at /mcp instead of stdio")
    args = parser.parse_args()

    if not args.http:
        mcp.run()  # talks to Claude over stdin/stdout
        return

    # Cloud Run tells the container which port to use through $PORT. 0.0.0.0 = accept connections from
    # outside the container, not just from itself. Locally it defaults to http://127.0.0.1:8000/mcp.
    hosted = "PORT" in os.environ
    if hosted and not os.environ.get("PUBLIC_URL"):
        # Never serve your dives to the open internet without sign-in.
        raise SystemExit("PUBLIC_URL must be set when hosted: it turns on sign-in.")
    mcp.run(
        "streamable-http",
        host="0.0.0.0" if hosted else "127.0.0.1",
        port=int(os.environ.get("PORT", 8000)),
        # Stateless: every request stands alone, so it doesn't matter which Cloud Run instance answers
        # or whether the instance went to sleep between two messages.
        stateless_http=True,
        json_response=True,  # plain JSON replies; none of our tools stream progress
    )


if __name__ == "__main__":
    main()
