"""Export my dives to a JSON file for the website's dashboard. Read-only.

Usage:
    uv run python scripts/export_dives.py                 # writes dives.json here
    uv run python scripts/export_dives.py path/to/out.json

The file holds only date, duration and max depth per dive: no login details.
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
        }
        for d in dives
    ],
}

with open(out_path, "w") as f:
    json.dump(snapshot, f, indent=2)

print(f"Saved {len(dives)} dives to {out_path}")
