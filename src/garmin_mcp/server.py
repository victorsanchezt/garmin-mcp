"""Garmin MCP server: lets Claude read the user's Garmin Connect data.

This file is only the MCP layer: which tools, resources and prompts to offer.
Fetching is done by official.py (Garmin's Personal API) and unofficial.py (garminconnect).
"""
import json
import statistics
from datetime import datetime, timedelta
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError
from mcp.server.mcpserver.prompts.base import UserMessage
from mcp_types import EmbeddedResource, TextResourceContents
from pydantic import Field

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
        "fast_ascents": _fast_ascent_baseline(dives[:BASELINE_DIVES]),  # my most recent 20 dives
    }  # no GPS here on purpose



@mcp.tool()
def get_dive_summary() -> dict:
    """Totals across all dives: count, hours underwater, deepest, longest, first and last dive,
    and my usual safety stop (mean fluctuation as standard deviation of depth, its spread,
    mean duration and depth), and my usual fast-ascent episodes per dive over my most recent
    20 dives with two upper limits (mean + 3 SD, and a c-chart limit for counts).
    Use it to compare one dive with my usual.
    The first call can be slow: it reads every dive's depth trace once, then uses a cache.
    """
    # Same function as the dives://summary resource: one function, two doors. Clients that
    # don't show resources (like Claude Desktop) can still reach it through this tool.
    return dive_summary()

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
    deviation of depth: lower is steadier), max ascent rate in m/min, seconds spent ascending
    faster than 9 m/min (total, longest unbroken stretch, and episodes of 5 s or more, compared
    with the 20 dives before it: mean + 3 SD and c-chart limits, above_3sd, above_c_chart), minimum no-decompression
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
        "fast_ascent_s": None,  # total seconds ascending faster than 9 m/min (5 s rolling rate)
        "longest_fast_ascent_s": None,  # longest unbroken stretch of that
        "fast_ascent_episodes": None,  # separate runs of 5 s or more: roughly how often the watch warned
        "min_ndl_min": None,
        "profile_step_seconds": unofficial.TRACE_STEP_SECONDS,
        "depth_profile": None,  # [[seconds, depth_m], ...]
    }  # no GPS here on purpose
    try:
        metrics = unofficial.dive_metrics(activity_id)
    except Exception as e:  # unofficial API down or tokens expired: still return the official fields
        result["note"] = f"Depth data unavailable from the unofficial garminconnect API: {e}"
        return result
    for key in ("depth_profile", "coldest_water_c", "safety_stop", "max_ascent_rate_m_min",
                "fast_ascent_s", "longest_fast_ascent_s", "fast_ascent_episodes", "min_ndl_min"):
        result[key] = metrics[key]
    profile = metrics["depth_profile"]
    if profile:
        result["avg_depth_m"] = round(sum(p[1] for p in profile) / len(profile), 1)
    # Compare with the dives just before this one, so the dive isn't part of its own baseline.
    baseline = _fast_ascent_baseline(dives[i + 1:i + 1 + BASELINE_DIVES])
    episodes = metrics["fast_ascent_episodes"]
    if baseline.get("limit_3sd") is not None and episodes is not None:
        baseline["above_3sd"] = episodes > baseline["limit_3sd"]
        baseline["above_c_chart"] = episodes > baseline["c_chart_limit"]
    result["fast_ascent_baseline"] = baseline
    return result


BASELINE_DIVES = 20  # rolling baseline: my most recent 20 dives, so it moves as my diving improves
MIN_BASELINE_DIVES = 10  # with fewer, the SD is too uncertain for a 3 SD limit to mean much


def _fast_ascent_baseline(dives: list[dict]) -> dict:
    """Usual number of fast-ascent episodes per dive, and two upper limits for "unusual".

    limit_3sd: mean + 3 SD (the habit; assumes roughly normal data).
    c_chart_limit: mean + 3 * sqrt(mean), Shewhart's c-chart for counts (assumes Poisson counts).
    """
    try:
        counts = [c for d in dives
                  if (c := unofficial.dive_metrics(str(d["activity_id"]))["fast_ascent_episodes"]) is not None]
    except Exception as e:
        return {"note": f"Unavailable from the unofficial garminconnect API: {e}"}
    if len(counts) < MIN_BASELINE_DIVES:
        return {"dives": len(counts), "note": f"Too few earlier dives for a baseline (need {MIN_BASELINE_DIVES})."}
    mean, sd = statistics.fmean(counts), statistics.stdev(counts)
    return {
        "dives": len(counts),
        "first_date": dives[len(dives) - 1]["start_local"][:10],
        "last_date": dives[0]["start_local"][:10],
        "mean_episodes": round(mean, 2),
        "sd_episodes": round(sd, 2),
        "limit_3sd": round(mean + 3 * sd, 2),
        "c_chart_limit": round(mean + 3 * mean ** 0.5, 2),
    }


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

if __name__ == "__main__":
    mcp.run()  # talks to Claude over stdin/stdout
