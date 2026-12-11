"""Walks the whole sign-in flow against a local server in fake-login mode and prints PASS/FAIL per check.

Start the server first:
  PUBLIC_URL=http://localhost:8000 AUTH_FAKE_LOGIN=1 ALLOWED_EMAILS=victor@test.com uv run python -m garmin_mcp.server --http
"""
import base64, hashlib, secrets, anyio, httpx2 as httpx
from urllib.parse import urlparse, parse_qs
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
B = "http://localhost:8000"
def check(label, ok): print(("PASS " if ok else "FAIL ") + label)
c = httpx.Client(base_url=B)
r = c.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}, headers={"Accept":"application/json, text/event-stream"})
check("no token -> 401 with resource_metadata", r.status_code == 401 and "resource_metadata" in r.headers.get("www-authenticate",""))
print("   ", r.headers.get("www-authenticate"))
prm = c.get("/.well-known/oauth-protected-resource/mcp").json(); print("   PRM", prm)
asm = c.get("/.well-known/oauth-authorization-server").json(); print("   AS endpoints", {k:v for k,v in asm.items() if k.endswith("endpoint")})
bad = c.post("/register", json={"redirect_uris":["https://evil.example/cb"],"client_name":"evil","token_endpoint_auth_method":"none"})
check("evil redirect refused at registration", bad.status_code == 400)
reg = c.post("/register", json={"redirect_uris":["http://localhost:9999/callback"],"client_name":"test","token_endpoint_auth_method":"none","grant_types":["authorization_code","refresh_token"],"response_types":["code"]}).json()
cid = reg["client_id"]
def login(email):
    v = secrets.token_urlsafe(48); ch = base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
    r = c.get("/authorize", params={"response_type":"code","client_id":cid,"redirect_uri":"http://localhost:9999/callback","code_challenge":ch,"code_challenge_method":"S256","state":"xyz","scope":"dives","resource":B+"/mcp"})
    loc = r.headers["location"]; txn = parse_qs(urlparse(loc).query)["txn"][0]
    page = c.get(loc.replace(B, ""))
    check(f"login page shown ({email})", page.status_code == 200 and "test (localhost:9999)" in page.text)
    done = c.post("/login/complete", json={"txn": txn, "id_token": email}).json()
    again = c.post("/login/complete", json={"txn": txn, "id_token": email})
    check("sign-in link is single use", again.status_code == 400)
    return v, parse_qs(urlparse(done["redirect"]).query)
_, q = login("intruder@example.com")
check("not-allowed email -> access_denied back to client", q.get("error") == ["access_denied"] and q.get("state") == ["xyz"])
v, q = login("Victor@Test.com")
code = q["code"][0]
tok = c.post("/token", data={"grant_type":"authorization_code","code":code,"redirect_uri":"http://localhost:9999/callback","client_id":cid,"code_verifier":v}).json()
check("code -> tokens", "access_token" in tok and "refresh_token" in tok)
r2 = c.post("/token", data={"grant_type":"authorization_code","code":code,"redirect_uri":"http://localhost:9999/callback","client_id":cid,"code_verifier":v})
check("code can't be reused", r2.status_code == 400)
async def mcp_call(t):
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {t}"}) as h:
        async with streamable_http_client(B + "/mcp", http_client=h) as (r, w, *_):
            async with ClientSession(r, w) as s:
                await s.initialize(); return [t.name for t in (await s.list_tools()).tools]
check("MCP with token lists tools: " + str(anyio.run(mcp_call, tok["access_token"])), True)
new = c.post("/token", data={"grant_type":"refresh_token","refresh_token":tok["refresh_token"],"client_id":cid}).json()
check("refresh -> new tokens", "access_token" in new)
old = c.post("/token", data={"grant_type":"refresh_token","refresh_token":tok["refresh_token"],"client_id":cid})
check("old refresh token rejected (rotation)", old.status_code == 400)
r = c.post("/mcp", json={}, headers={"Authorization":"Bearer nope","Accept":"application/json, text/event-stream"})
check("bogus token -> 401", r.status_code == 401)
check("health", c.get("/healthz").json() == {"ok": True})
