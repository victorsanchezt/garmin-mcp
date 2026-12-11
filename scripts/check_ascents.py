"""Ascent-rate check for every dive, to tune the fast-ascent fields. Read-only.

Usage:
    uv run --env-file .env python scripts/check_ascents.py    # writes ascent_check.json here

Per dive: date, max depth, fastest ascent (m/min), and the longest unbroken stretch
spent above an ascent-rate limit, for a few limit/smoothing combinations, so we can
pick the one that matches when the watch actually warned. Downloads every dive's
raw trace (slow). No GPS.
"""
import json

from garmin_mcp import unofficial
from garmin_mcp.server import list_dives

OUT = "ascent_check.json"
SETTINGS = [(9, 5), (9, 10), (10, 5), (10, 10), (12, 5)]  # (m/min limit, smoothing seconds)

rows = []
for n, d in enumerate(list_dives(), 1):
    print(f"  {n} {d['start_local'][:10]}", end="\r")
    samples = unofficial._samples(str(d["activity_id"]))
    row = {"start_local": d["start_local"], "max_depth_m": d["max_depth_m"],
           "max_ascent_rate_m_min": unofficial._max_ascent_rate(samples)}
    for limit, window in SETTINGS:
        unofficial.FAST_ASCENT_M_MIN, unofficial.FAST_ASCENT_SMOOTH_SECONDS = limit, window
        row[f"longest_s_over_{limit}_smooth_{window}s"] = unofficial._fast_ascent(samples)[1]
    rows.append(row)
with open(OUT, "w") as f:
    json.dump(rows, f, indent=2)
print(f"Saved {len(rows)} dives to {OUT}")
