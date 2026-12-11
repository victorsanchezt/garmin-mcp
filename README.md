# garmin-mcp

An MCP server that lets Claude, or any other MCP client, read my scuba dive data from Garmin Connect.

I built it to learn MCP with a practical example: in the AI future we're moving towards, MCPs are the new APIs. A step-by-step guide to how it works and how I built it is on my website: [Guide: What is an MCP?](https://vsanchez.pages.dev/guides/mcp/).

## How it fits together

![Architecture: Claude on Anthropic's servers; on my laptop the Claude desktop app (host) with its MCP client, talking to this server over stdio; the server reaching Garmin Connect through the official Personal API and the unofficial web API](docs/architecture.png)

1. **Claude**, the model, decides when to use a tool.
2. **The Claude desktop app** (the host) starts this server and passes requests to it.
3. **The MCP client** inside the app does the actual calling, over stdio (JSON-RPC messages through the program's input and output).
4. **This server** answers, using one of two routes into Garmin.
5. **Garmin Connect** holds the dives.

## What it offers

**Tools** (Claude decides when to call them)
- `list_dives(max_minutes?)`: every single-gas scuba dive, newest first, with date, duration, max depth and GPS point.
- `get_dive(activity_id)`: one dive in detail. Average depth, coldest water, surface interval, safety stop (duration, depth and steadiness), max ascent rate, minimum no-decompression time and the depth profile. No GPS.

**Resources** (data you or a prompt attach)
- `dives://summary`: totals across all dives, plus your usual safety stop, recomputed on every read.
- `dives://{activity_id}`: one dive, the same data as `get_dive`. One function, two doors.

**Prompts** (ready-made requests)
- `review_dive_log(year?)`: trends in depth, duration and how often you dive.
- `debrief_dive(activity_id)`: a dive-buddy style review of one dive's profile and safety stop.

Not every client shows resources and prompts yet. Claude Desktop showed only the tools for this local server.

## Code layout

- `src/garmin_mcp/server.py`: the MCP layer only, defining which tools, resources and prompts exist.
- `src/garmin_mcp/official.py`: Garmin's official Personal API, for the dive list. Uses an API key.
- `src/garmin_mcp/unofficial.py`: the community-built `garminconnect` library, for per-second depth data the official API doesn't offer. Garmin can change it without notice, so it's kept in this one file. Results are cached per dive in `~/.cache/garmin-mcp/dives/`.

## Setup

You need Python 3.13, [uv](https://docs.astral.sh/uv/), a Garmin Connect account and the Claude desktop app.

1. **Install:**
   ```
   git clone https://github.com/victorsanchezt/garmin-mcp
   cd garmin-mcp
   uv sync
   ```
2. **Official API key:** create one in [Garmin Connect's settings](https://connect.garmin.com/app/settings/personalApiToken) and put it in a `.env` file at the top of the project:
   ```
   GARMIN_PERSONAL_API_KEY=your-key
   ```
   `.env` is gitignored.
3. **Unofficial login, for depth profiles:** run once. It asks for your Garmin email and password and saves login tokens in `~/.garminconnect`. The password itself isn't stored.
   ```
   uv run python scripts/login_garminconnect.py
   ```
4. **Connect to Claude:** in the Claude desktop app, open Settings, then Developer, then Edit Config, and add the entry below. Use your own paths; `command` must be the full path to uv (`which uv`). Then restart the app.
   ```json
   {
     "mcpServers": {
       "garmin": {
         "command": "/Users/you/.local/bin/uv",
         "args": [
           "--directory", "/Users/you/code/garmin-mcp",
           "run", "--env-file", ".env",
           "python", "-m", "garmin_mcp.server"
         ]
       }
     }
   }
   ```
5. **Ask** "How deep was my deepest dive?"

## Run it as a web server

The same server can answer web requests instead of stdio, which is what a hosted connector needs:
```
uv run --env-file .env python -m garmin_mcp.server --http
```
It listens at `http://127.0.0.1:8000/mcp`, with no sign-in, so only your own machine can reach it.

### Sign-in (hosted)

Set `PUBLIC_URL` (the server's public address) and sign-in turns on (`src/garmin_mcp/auth.py`). The server becomes a small OAuth server that Claude registers with; the login itself is "Sign in with GitHub" through Firebase Authentication, and only emails in `ALLOWED_EMAILS` get in. Tokens are stored hashed, in Firestore on Cloud Run and in memory locally. Only Claude's callback (`https://claude.ai/api/mcp/auth_callback`) and `localhost` may receive tokens.

| Setting | What it is |
|---|---|
| `PUBLIC_URL` | e.g. `https://garmin-mcp-xxxx.run.app`; turns sign-in on. Required when `$PORT` is set |
| `FIREBASE_API_KEY`, `FIREBASE_AUTH_DOMAIN`, `FIREBASE_PROJECT_ID` | from the Firebase web app's `firebaseConfig` (public values) |
| `ALLOWED_EMAILS` | comma-separated emails allowed to sign in |
| `AUTH_FAKE_LOGIN=1` | local testing only: type an email instead of signing in. Ignored on Cloud Run |

To try the real GitHub sign-in locally, start the server with `PUBLIC_URL=http://localhost:8000`, then run `uv run python scripts/try_signin.py`: it plays Claude, opens your browser to sign in and lists the tools. `scripts/check_signin.py` walks the whole flow in fake-login mode.

## Testing without Claude

These scripts start the server the way the Claude app does and save what it says to a file. All of them are read-only.

- `scripts/capture_exchange.py`: a bare-bones MCP client. Records a real `initialize`, `tools/list` and `tools/call` exchange to `mcp_exchange.json`.
- `scripts/check_resources.py`: lists and reads every resource and prompt into `resources_check.json`.

## Other scripts

- `scripts/export_dives.py`: exports dives with depth traces to `dives.json`, for the charts on my website.
- `scripts/find_short_dives.py`, `scripts/delete_short_dives.py`: find and remove two-minute "dives" logged by the watch's automatic dive mode.
- `scripts/count_dives.py`, `scripts/check_depth_trace.py`: quick checks.

The output files can include GPS locations, so they're gitignored.
