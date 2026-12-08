"""Export my dives to a JSON file for the website's dashboard. Read-only.

Usage:
    uv run python scripts/export_dives.py                 # writes dives.json here
    uv run python scripts/export_dives.py path/to/out.json

Per dive: date, duration, max depth, a rounded location, the coldest water
temperature, and the depth trace thinned to one point every 15 seconds.
No login details are saved.
"""
import json
import sys
from datetime import date

from garminconnect import Garmin

from garmin_mcp.server import list_dives

TOKEN_DIR = "~/.garminconnect"
STEP_SECONDS = 15  # one trace point per 15 s: ~200 points for an hour-long dive

out_path = sys.argv[1] if len(sys.argv) > 1 else "dives.json"


def trace_for(garmin: Garmin, activity_id: int) -> tuple[list[list[float]], float | None]:
    """Return ([[seconds, depth_m], ...], coldest water temp) for one dive."""
    details = garmin.get_activity_details(str(activity_id), maxchart=5000)
    # Garmin sends a table: metricDescriptors names the columns, each row has a list of numbers.
    col = {m["key"]: m["metricsIndex"] for m in details.get("metricDescriptors", [])}
    rows = details.get("activityDetailMetrics", [])
    if "directDepth" not in col or "sumDuration" not in col:
        return [], None

    # Average the depth inside each 15-second bucket, so the curve keeps its shape but stays small.
    buckets: dict[int, list[float]] = {}
    temps = []
    for r in rows:
        m = r["metrics"]
        t, depth = m[col["sumDuration"]], m[col["directDepth"]]
        if t is None or depth is None:
            continue
        buckets.setdefault(int(t // STEP_SECONDS), []).append(depth)
        temp = m[col["directAirTemperature"]] if "directAirTemperature" in col else None
        if temp is not None and depth > 3:  # below 3 m the sensor reads the water, not your wrist
            temps.append(temp)
    trace = [[b * STEP_SECONDS, round(sum(v) / len(v), 1)] for b, v in sorted(buckets.items())]
    if trace and trace[-1][1] > 0:
        trace.append([trace[-1][0] + STEP_SECONDS, 0.0])  # finish at the surface
    return trace, (min(temps) if temps else None)


dives = list_dives()  # same function the MCP server uses, so the numbers match
dives.sort(key=lambda d: d["start_local"])  # oldest first, easier to chart

garmin = Garmin()
garmin.login(TOKEN_DIR)  # reuses the saved tokens, no password needed

out = []
for n, d in enumerate(dives, 1):
    print(f"  {n}/{len(dives)} {d['start_local'][:10]}", end="\r")
    trace, water_temp = trace_for(garmin, d["activity_id"])
    out.append({
        "date": d["start_local"][:10],
        "minutes": d["minutes"],
        "max_depth_m": d["max_depth_m"],
        # 3 decimals is about 100 m: plenty for a map pin, without pinpointing exact spots.
        "lat": round(d["lat"], 3) if d["lat"] is not None else None,
        "lon": round(d["lon"], 3) if d["lon"] is not None else None,
        "water_temp_c": water_temp,
        "trace": trace,
    })

snapshot = {"exported_on": date.today().isoformat(), "dive_count": len(out), "dives": out}
with open(out_path, "w") as f:
    json.dump(snapshot, f, separators=(",", ":"))  # compact: the traces make it long

located = sum(1 for d in out if d["lat"] is not None)
traced = sum(1 for d in out if d["trace"])
print(f"Saved {len(out)} dives to {out_path} ({located} with a location, {traced} with a depth trace)")
