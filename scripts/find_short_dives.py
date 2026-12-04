"""List single-gas dives shorter than 20 minutes. Read-only."""
from garmin_personal_api import (
    GarminPersonalApiClient,
    PersonalApiAuthenticator,
    resolve_api_key,
)

MAX_SECONDS = 20 * 60  # 20 minutes
PAGE_SIZE = 100        # how many dives to ask Garmin for at a time

# 1. Swap the API key (from .env) for an access token
with PersonalApiAuthenticator() as auth:
    token = auth.obtain_token(resolve_api_key())

# 2. Page through all single-gas dives, keeping the short ones
short_dives = []
with GarminPersonalApiClient(token.access_token) as client:
    start = 0
    while True:
        page = client.search_activities(
            start=start,
            limit=PAGE_SIZE,
            activity_type="diving",
            activity_sub_type="single_gas_diving",
        )
        if not page:  # no more dives
            break
        for dive in page:
            duration = dive.get("duration")
            if duration is not None and duration < MAX_SECONDS:
                short_dives.append(dive)
        start += PAGE_SIZE

# 3. Print one line per short dive
for dive in short_dives:
    print(
        f'{dive["activityId"]}  {dive["startTimeLocal"]}  '
        f'{dive["duration"] / 60:5.1f} min  '
        f'max depth {dive["maxDepth"] / 100:5.1f} m'
    )
print(f"\n{len(short_dives)} single-gas dives under 20 minutes")