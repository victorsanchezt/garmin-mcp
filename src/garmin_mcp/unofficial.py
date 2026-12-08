"""The community-built garminconnect API: per-second dive data the official API doesn't offer.

Logs in with tokens saved by scripts/login_garminconnect.py, never a password.
Garmin can change this API without notice, so all of it stays in this one file.
"""
from garminconnect import Garmin

TOKEN_DIR = "~/.garminconnect"
TRACE_STEP_SECONDS = 15  # one depth point per 15 s keeps an hour-long dive to ~240 points


def depth_trace(activity_id: str) -> tuple[list[list[float]], float | None]:
    """Return ([[seconds, depth_m], ...] every TRACE_STEP_SECONDS, coldest water temp in °C) for one dive."""
    garmin = Garmin()
    garmin.login(TOKEN_DIR)
    details = garmin.get_activity_details(activity_id, maxchart=5000)
    # Garmin sends a table: metricDescriptors names the columns, each row holds a list of numbers.
    col = {m["key"]: m["metricsIndex"] for m in details.get("metricDescriptors", [])}
    if "directDepth" not in col or "sumDuration" not in col:
        return [], None

    buckets: dict[int, list[float]] = {}
    temps = []
    for row in details.get("activityDetailMetrics", []):
        m = row["metrics"]
        t, depth = m[col["sumDuration"]], m[col["directDepth"]]
        if t is None or depth is None:
            continue
        buckets.setdefault(int(t // TRACE_STEP_SECONDS), []).append(depth)
        temp = m[col["directAirTemperature"]] if "directAirTemperature" in col else None
        if temp is not None and depth > 3:  # below 3 m the sensor reads the water, not your wrist
            temps.append(temp)
    trace = [[b * TRACE_STEP_SECONDS, round(sum(v) / len(v), 1)] for b, v in sorted(buckets.items())]
    return trace, (min(temps) if temps else None)
