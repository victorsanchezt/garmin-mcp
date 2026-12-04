"""Log in to Garmin Connect once (unofficial route) and save tokens. Read-only."""
import getpass

from garminconnect import Garmin

TOKEN_DIR = "~/.garminconnect"  # saved login tokens live here, outside the project

email = input("Garmin email: ")
password = getpass.getpass("Garmin password (hidden as you type): ")

garmin = Garmin(email, password, prompt_mfa=lambda: input("MFA code: "))
garmin.login(TOKEN_DIR)
print(f"Logged in as {garmin.get_full_name()}. Tokens saved in {TOKEN_DIR}")