"""Sign in to a running server for real, the way Claude does, and list its tools.

Plays the part of Claude: registers itself, opens your browser on the sign-in page, catches the
redirect on http://localhost:9999/callback, swaps the code for a token and makes one MCP call.

  uv run --env-file .env python scripts/try_signin.py                 # local server on :8000
  uv run python scripts/try_signin.py https://<your-cloud-run-url>    # hosted server
"""
import base64
import hashlib
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import anyio
import httpx2 as httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")
CALLBACK = "http://localhost:9999/callback"
result: dict = {}


class Callback(BaseHTTPRequestHandler):
    def do_GET(self):
        result.update({k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()})
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Done, you can close this tab and go back to the terminal.")

    def log_message(self, *args):
        pass


def main() -> None:
    c = httpx.Client(base_url=BASE, timeout=30)
    client = c.post("/register", json={
        "client_name": "try_signin.py", "redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
    }).json()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = f"{BASE}/authorize?" + urlencode({
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": CALLBACK,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "try", "scope": "dives",
        "resource": f"{BASE}/mcp",
    })

    server = HTTPServer(("localhost", 9999), Callback)
    threading.Thread(target=server.handle_request, daemon=True).start()
    print("Opening your browser to sign in...\n", url)
    webbrowser.open(url)
    while not result:
        anyio.run(anyio.sleep, 0.5)

    if "error" in result:
        sys.exit(f"Sign-in refused: {result.get('error_description', result['error'])}")
    token = c.post("/token", data={
        "grant_type": "authorization_code", "code": result["code"], "redirect_uri": CALLBACK,
        "client_id": client["client_id"], "code_verifier": verifier,
    }).json()
    print("Got an access token, valid for", token["expires_in"], "seconds.")

    async def call() -> None:
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token['access_token']}"}, timeout=60) as h:
            async with streamable_http_client(f"{BASE}/mcp", http_client=h) as (r, w, *_):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    print("Tools:", [t.name for t in (await s.list_tools()).tools])

    anyio.run(call)


if __name__ == "__main__":
    main()
