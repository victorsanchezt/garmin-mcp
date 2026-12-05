"""Export my dives to a JSON file for the website's dashboard. Read-only.

Usage:
    uv run python scripts/export_dives.py                 # writes dives.json here
    uv run python scripts/export_dives.py path/to/out.json

The file holds date, duration, max depth and a rounded location per dive: no login details.
"""
import json
import sys
from datetime import date

from garmin_mcp.server import list_dives

out_path = sys.argv[1] if len(sys.argv) > 1 else "dives.json"

dives = list_dives()  # same function the MCP server uses, so the numbers match
dives.sort(key=lambda d: d["start_local"])  # oldest first, easier to chart

snapshot = {
    "exported_on": date.today().isoformat(),
    "dive_count": len(dives),
    "dives": [
        {
            "date": d["start_local"][:10],
            "minutes": d["minutes"],
            "max_depth_m": d["max_depth_m"],
            # 3 decimals is about 100 m: plenty for a map pin, without pinpointing exact spots.
            "lat": round(d["lat"], 3) if d["lat"] is not None else None,
            "lon": round(d["lon"], 3) if d["lon"] is not None else None,
        }
        for d in dives
    ],
}

with open(out_path, "w") as f:
    json.dump(snapshot, f, indent=2)

located = sum(1 for d in snapshot["dives"] if d["lat"] is not None)
print(f"Saved {len(dives)} dives to {out_path} ({located} with a location)")
