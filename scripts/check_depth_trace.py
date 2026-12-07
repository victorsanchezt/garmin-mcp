"""Check whether Garmin has a second-by-second depth trace for a dive. Read-only.

Fetches your most recent real dive (20+ minutes), prints which measurements Garmin
recorded through the dive, and saves the raw reply to dive_trace_sample.json
(gitignored: it can include location).
"""
import json

from garminconnect import Garmin

from garmin_mcp.server import list_dives

TOKEN_DIR = "~/.garminconnect"

dive = next(d for d in list_dives() if d["minutes"] >= 20)  # newest first
print(f"Dive {dive['activity_id']} on {dive['start_local']}: {dive['minutes']} min, {dive['max_depth_m']} m")

garmin = Garmin()
garmin.login(TOKEN_DIR)  # reuses the saved tokens, no password needed
details = garmin.get_activity_details(str(dive["activity_id"]), maxchart=5000)

with open("dive_trace_sample.json", "w") as f:
    json.dump(details, f, indent=2, default=str)

# Garmin sends the trace as a table: "metricDescriptors" names the columns,
# "activityDetailMetrics" holds one row of numbers per sample.
columns = {m["key"]: m["metricsIndex"] for m in details.get("metricDescriptors", [])}
rows = details.get("activityDetailMetrics", [])
print(f"\n{len(rows)} samples. Measurements recorded:")
for key in sorted(columns):
    print(f"  {key}")

depth_key = next((k for k in columns if "depth" in k.lower()), None)
if depth_key and rows:
    i = columns[depth_key]
    values = [r["metrics"][i] for r in rows if r["metrics"][i] is not None]
    print(f"\nDepth trace found in '{depth_key}': {len(values)} values, first ten: {values[:10]}")
else:
    print("\nNo depth column in this reply.")
print("Full reply saved to dive_trace_sample.json")
