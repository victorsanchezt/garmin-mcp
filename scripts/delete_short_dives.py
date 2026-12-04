"""Delete the 23 short single-gas dives approved on 2026-12-04.

Dry run by default (deletes nothing). Add --yes to delete for real.
"""
import sys
import time

from garminconnect import Garmin

TOKEN_DIR = "~/.garminconnect"
MAX_SECONDS = 20 * 60

APPROVED_IDS = [
    25264416678, 25264415998, 25264415374, 25264414799, 23525611083,
    23525610036, 23521621274, 23509802364, 23509800769, 23509532838,
    23508721543, 23508718673, 23508616541, 23508616609, 23508616582,
    23508616580, 23508616572, 23508616501, 23489840413, 23488300981,
    23486776056, 23478760612, 23477438915,
]

really_delete = "--yes" in sys.argv

garmin = Garmin()
garmin.login(TOKEN_DIR)  # reuses the saved tokens, no password needed

deleted = skipped = would_delete = 0
for activity_id in APPROVED_IDS:
    try:
        activity = garmin.get_activity(str(activity_id))
    except Exception as e:
        print(f"{activity_id}  SKIP  could not fetch it ({e})")
        skipped += 1
        continue

    type_key = (activity.get("activityTypeDTO") or {}).get("typeKey")
    summary = activity.get("summaryDTO") or {}
    duration = summary.get("duration")
    start = summary.get("startTimeLocal", "?")

    # Safety check: only single-gas dives that really are under 20 minutes
    if type_key != "single_gas_diving" or duration is None or duration >= MAX_SECONDS:
        print(f"{activity_id}  SKIP  type={type_key} duration={duration}")
        skipped += 1
        continue

    if not really_delete:
        print(f"{activity_id}  WOULD DELETE  {start}  {duration / 60:.1f} min")
        would_delete += 1
        continue

    try:
        garmin.delete_activity(str(activity_id))
        print(f"{activity_id}  DELETED  {start}  {duration / 60:.1f} min")
        deleted += 1
    except Exception as e:
        print(f"{activity_id}  FAILED  {e}")
        skipped += 1
    time.sleep(1)  # pause between deletes to be gentle with Garmin

if really_delete:
    print(f"\nDeleted {deleted}, skipped/failed {skipped}")
else:
    print(f"\nDRY RUN: would delete {would_delete}, would skip {skipped}. Nothing was deleted.")