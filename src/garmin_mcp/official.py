"""Garmin's official Personal API: activity lists and summaries. Logs in with your API key."""
from garmin_personal_api import (
    GarminPersonalApiClient,
    PersonalApiAuthenticator,
    resolve_api_key,
)


def _client() -> GarminPersonalApiClient:
    """Swap the API key for an access token and return a Garmin client."""
    with PersonalApiAuthenticator() as auth:
        token = auth.obtain_token(resolve_api_key())
    return GarminPersonalApiClient(token.access_token)


def fetch_dives() -> list[dict]:
    """Every single-gas scuba dive in Garmin Connect, newest first, as Garmin sends them."""
    dives = []
    with _client() as client:
        start = 0
        while True:
            page = client.search_activities(
                start=start,
                limit=100,
                activity_type="diving",
                activity_sub_type="single_gas_diving",
            )
            if not page:
                break
            dives.extend(page)
            start += 100
    return dives
