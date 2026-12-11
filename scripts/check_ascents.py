"""Fast-ascent fields for every dive, to check them and to work out a baseline. Read-only.

Usage:
    uv run --env-file .env python scripts/check_ascents.py    # writes ascent_check.json here

Per dive: date, max depth, fastest ascent (m/min), and the time spent ascending faster
than 9 m/min: total, longest unbroken stretch, and episodes of 5 s or more.
The first run downloads every dive's trace (slow); later runs use the cache. No GPS.
"""
import json

from garmin_mcp import unofficial
from garmin_mcp.server import list_dives

OUT = "ascent_check.json"

rows = []
for n, d in enumerate(list_dives(), 1):
    print(f"  {n} {d['start_local'][:10]}", end="\r")
    m = unofficial.dive_metrics(str(d["activity_id"]))
    rows.append({
        "start_local": d["start_local"],
        "max_depth_m": d["max_depth_m"],
        "max_ascent_rate_m_min": m["max_ascent_rate_m_min"],
        "fast_ascent_s": m["fast_ascent_s"],
        "longest_fast_ascent_s": m["longest_fast_ascent_s"],
        "fast_ascent_episodes": m["fast_ascent_episodes"],
    })
with open(OUT, "w") as f:
    json.dump(rows, f, indent=2)
print(f"Saved {len(rows)} dives to {OUT}")
