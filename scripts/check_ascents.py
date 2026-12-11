"""Ascent-rate check for every dive, to validate the fast-ascent fields. Read-only.

Usage:
    uv run python scripts/check_ascents.py    # writes ascent_check.json here

Per dive: date, max depth, fastest ascent (m/min), and the seconds spent ascending
faster than 9 m/min (total and longest unbroken stretch). No GPS.
The first run downloads every dive's trace (slow); later runs use the cache.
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
        "activity_id": d["activity_id"],
        "start_local": d["start_local"],
        "max_depth_m": d["max_depth_m"],
        "max_ascent_rate_m_min": m["max_ascent_rate_m_min"],
        "fast_ascent_s": m["fast_ascent_s"],
        "longest_fast_ascent_s": m["longest_fast_ascent_s"],
        "flag_5s": (m["longest_fast_ascent_s"] or 0) >= 5,
    })
with open(OUT, "w") as f:
    json.dump(rows, f, indent=2)
print(f"Saved {len(rows)} dives to {OUT} ({sum(r['flag_5s'] for r in rows)} with a fast ascent of 5 s or more)")
