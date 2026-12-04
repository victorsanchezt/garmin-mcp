"""Count dives by type, with date ranges. Read-only."""
from collections import defaultdict

from garmin_personal_api import (
    GarminPersonalApiClient,
    PersonalApiAuthenticator,
    resolve_api_key,
)

PAGE_SIZE = 100

with PersonalApiAuthenticator() as auth:
    token = auth.obtain_token(resolve_api_key())

dives = []
with GarminPersonalApiClient(token.access_token) as client:
    start = 0
    while True:
        page = client.search_activities(start=start, limit=PAGE_SIZE, activity_type="diving")
        if not page:
            break
        dives.extend(page)
        start += PAGE_SIZE

by_type = defaultdict(list)
for d in dives:
    by_type[d["activityType"]["typeKey"]].append(d["startTimeLocal"][:10])

print(f"All dives: {len(dives)}")
for type_key, dates in sorted(by_type.items()):
    print(f"  {type_key:20} {len(dates):4}   {min(dates)} to {max(dates)}")