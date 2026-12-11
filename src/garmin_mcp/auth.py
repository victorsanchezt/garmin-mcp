"""Sign-in for the hosted server: a small OAuth server that Claude talks to, with Firebase doing the login.

Only used with --http when PUBLIC_URL is set. Claude Desktop over stdio never touches this file.

How a sign-in goes:
1. Claude registers itself here (/register) and sends you to /authorize.
2. /authorize remembers the request and sends you to our /login page.
3. /login shows "Sign in with GitHub". Firebase does the GitHub part and hands the page an ID token
   (a signed note from Google saying "this is <email>, verified").
4. The page posts that ID token to /login/complete. We check Google's signature and that the email
   is on ALLOWED_EMAILS, then send the browser back to Claude with a one-time code.
5. Claude swaps the code for an access token (/token) and sends it with every MCP request.
   Access tokens last an hour; Claude renews them with a refresh token, so you sign in once.

Tokens are random strings. We store only their SHA-256 hash, so a leaked database can't be replayed.
Storage is Firestore on Cloud Run (survives restarts) and plain memory when running locally.
"""
import hashlib
import html
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import google.auth.transport.requests
from google.oauth2 import id_token
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

SCOPE = "dives"
ACCESS_TTL = 60 * 60  # 1 hour
REFRESH_TTL = 30 * 24 * 60 * 60  # 30 days; each refresh hands out a new one
CODE_TTL = 5 * 60
PENDING_TTL = 10 * 60  # time you have to finish signing in

# Only these apps may receive tokens. Anyone can register a client (that's how Claude connects),
# but a client that wants its tokens sent anywhere else is refused, so a look-alike app can't
# phish a token out of you.
CLAUDE_CALLBACKS = {"https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback"}
LOOPBACK_HOSTS = {"localhost", "127.0.0.1"}  # Claude Code and local tests use http://localhost:<port>/callback


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _redirect_allowed(uri: str) -> bool:
    if uri in CLAUDE_CALLBACKS:
        return True
    u = urlparse(uri)
    return u.scheme == "http" and u.hostname in LOOPBACK_HOSTS


# ---------------------------------------------------------------- storage


class MemoryStore:
    """Keeps everything in a dict. Fine locally; lost on restart."""

    def __init__(self) -> None:
        self._data: dict[str, dict[str, dict]] = {}

    async def put(self, kind: str, key: str, value: dict) -> None:
        self._data.setdefault(kind, {})[key] = value

    async def get(self, kind: str, key: str) -> dict | None:
        return self._data.get(kind, {}).get(key)

    async def delete(self, kind: str, key: str) -> None:
        self._data.get(kind, {}).pop(key, None)


class FirestoreStore:
    """One Firestore collection per kind (clients, pending, codes, access, refresh). Survives restarts."""

    def __init__(self, project: str | None) -> None:
        from google.cloud import firestore  # imported here so local runs don't need Google credentials

        self._db = firestore.AsyncClient(project=project)

    async def put(self, kind: str, key: str, value: dict) -> None:
        await self._db.collection(f"oauth_{kind}").document(key).set(value)

    async def get(self, kind: str, key: str) -> dict | None:
        snap = await self._db.collection(f"oauth_{kind}").document(key).get()
        return snap.to_dict() if snap.exists else None

    async def delete(self, kind: str, key: str) -> None:
        await self._db.collection(f"oauth_{kind}").document(key).delete()


# ---------------------------------------------------------------- the OAuth server


class FirebaseOAuthProvider:
    """Implements the MCP SDK's OAuthAuthorizationServerProvider; the SDK serves the endpoints."""

    def __init__(self, public_url: str, store: MemoryStore | FirestoreStore) -> None:
        self.public_url = public_url
        self.resource = f"{public_url}/mcp"
        self.store = store

    # -- client registration (Claude registers itself the first time you add the connector)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data = await self.store.get("clients", client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        bad = [str(u) for u in client_info.redirect_uris or [] if not _redirect_allowed(str(u))]
        if bad:
            raise RegistrationError("invalid_redirect_uri", f"Not an allowed redirect: {', '.join(bad)}")
        await self.store.put("clients", client_info.client_id, client_info.model_dump(mode="json"))

    # -- authorize: park the request and send the browser to our login page

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        txn = secrets.token_urlsafe(32)
        await self.store.put("pending", _hash(txn), {
            "client_id": client.client_id,
            "client_name": client.client_name or "an MCP app",
            "params": params.model_dump(mode="json"),
            "expires_at": time.time() + PENDING_TTL,
        })
        return f"{self.public_url}/login?txn={txn}"

    async def complete_login(self, txn: str, firebase_id_token: str) -> str:
        """Called by /login/complete. Returns the URL to send the browser back to Claude."""
        pending = await self.store.get("pending", _hash(txn))
        await self.store.delete("pending", _hash(txn))  # single use
        if not pending or pending["expires_at"] < time.time():
            raise AuthorizeError("access_denied", "This sign-in link has expired. Start again from Claude.")

        user = verify_firebase_user(firebase_id_token)  # raises if the token isn't genuine
        params = AuthorizationParams.model_validate(pending["params"])
        if user["email"] not in allowed_emails():
            # Send the "no" back to Claude so it shows an error instead of hanging.
            return construct_redirect_uri(
                str(params.redirect_uri), error="access_denied",
                error_description=f"{user['email']} isn't allowed on this server", state=params.state,
            )

        code = secrets.token_urlsafe(32)
        await self.store.put("codes", _hash(code), AuthorizationCode(
            code=_hash(code),
            scopes=params.scopes or [SCOPE],
            expires_at=time.time() + CODE_TTL,
            client_id=pending["client_id"],
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource or self.resource,
            subject=user["uid"],  # Firebase's id for the person: what per-user data will hang off later
        ).model_dump(mode="json"))
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    # -- token endpoint

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        data = await self.store.get("codes", _hash(authorization_code))
        if not data or data["client_id"] != client.client_id or data["expires_at"] < time.time():
            return None
        return AuthorizationCode.model_validate(data)

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        await self.store.delete("codes", authorization_code.code)  # codes work once
        return await self._issue(client.client_id, authorization_code.scopes,
                                 authorization_code.resource, authorization_code.subject)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        data = await self.store.get("refresh", _hash(refresh_token))
        if not data or data["client_id"] != client.client_id or data["expires_at"] < time.time():
            return None
        return RefreshToken.model_validate(data)

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        await self.store.delete("refresh", refresh_token.token)  # rotate: the old one stops working
        return await self._issue(client.client_id, scopes or refresh_token.scopes,
                                 refresh_token.resource, refresh_token.subject)

    async def _issue(self, client_id: str, scopes: list[str], resource: str | None, subject: str | None) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = int(time.time())
        common = {"client_id": client_id, "scopes": scopes, "resource": resource, "subject": subject}
        await self.store.put("access", _hash(access), {**common, "token": _hash(access), "expires_at": now + ACCESS_TTL,
                                                       "refresh": _hash(refresh)})
        await self.store.put("refresh", _hash(refresh), {**common, "token": _hash(refresh),
                                                         "expires_at": now + REFRESH_TTL, "access": _hash(access)})
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          refresh_token=refresh, scope=" ".join(scopes))

    # -- every MCP request: is this bearer token one of ours and still valid?

    async def load_access_token(self, token: str) -> AccessToken | None:
        data = await self.store.get("access", _hash(token))
        if not data or data["expires_at"] < time.time():
            return None
        return AccessToken.model_validate({k: v for k, v in data.items() if k != "refresh"})

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        # token.token is already the hash. Revoke the pair, whichever half we were given.
        for kind, other in (("access", "refresh"), ("refresh", "access")):
            data = await self.store.get(kind, token.token)
            if data:
                await self.store.delete(other, data.get(other, ""))
                await self.store.delete(kind, token.token)


# ---------------------------------------------------------------- Firebase


def firebase_config() -> dict[str, str]:
    """The public settings the sign-in page needs (they're in every Firebase web page, not secrets)."""
    return {
        "apiKey": os.environ.get("FIREBASE_API_KEY", ""),
        "authDomain": os.environ.get("FIREBASE_AUTH_DOMAIN", ""),
        "projectId": os.environ.get("FIREBASE_PROJECT_ID", ""),
    }


def allowed_emails() -> set[str]:
    return {e.strip().lower() for e in os.environ.get("ALLOWED_EMAILS", "").split(",") if e.strip()}


def verify_firebase_user(token: str) -> dict[str, str]:
    """Check Google's signature on a Firebase ID token and return the verified uid and email."""
    if os.environ.get("AUTH_FAKE_LOGIN") == "1" and "K_SERVICE" not in os.environ:
        # Local testing only (never on Cloud Run): the "token" is just an email.
        return {"uid": f"fake:{token}", "email": token.lower()}
    claims = id_token.verify_firebase_token(
        token, google.auth.transport.requests.Request(), audience=os.environ["FIREBASE_PROJECT_ID"]
    )
    if not claims.get("email") or not claims.get("email_verified"):
        raise AuthorizeError("access_denied", "Your sign-in didn't include a verified email.")
    return {"uid": claims["sub"], "email": claims["email"].lower()}


# ---------------------------------------------------------------- wiring


LOGIN_HTML = (Path(__file__).parent / "login.html").read_text()


def setup(public_url: str) -> tuple[dict[str, Any], list[tuple[str, list[str], Any]]]:
    """MCPServer keyword arguments for auth, plus the extra /login routes."""
    public_url = public_url.rstrip("/")
    on_cloud_run = "K_SERVICE" in os.environ
    store = FirestoreStore(os.environ.get("FIREBASE_PROJECT_ID")) if on_cloud_run else MemoryStore()
    provider = FirebaseOAuthProvider(public_url, store)

    async def login_page(request: Request) -> Response:
        txn = request.query_params.get("txn", "")
        pending = await store.get("pending", _hash(txn))
        if not pending:
            return HTMLResponse("<p>This sign-in link has expired. Start again from Claude.</p>", status_code=400)
        redirect_host = urlparse(pending["params"]["redirect_uri"]).netloc
        page = (LOGIN_HTML
                .replace("{{CONFIG}}", json.dumps(firebase_config()))
                .replace("{{TXN}}", json.dumps(txn))
                .replace("{{FAKE}}", "true" if os.environ.get("AUTH_FAKE_LOGIN") == "1" and not on_cloud_run else "false")
                .replace("{{CLIENT}}", html.escape(f"{pending['client_name']} ({redirect_host})")))
        return HTMLResponse(page)

    async def login_complete(request: Request) -> Response:
        body = await request.json()
        try:
            url = await provider.complete_login(str(body.get("txn", "")), str(body.get("id_token", "")))
        except AuthorizeError as e:
            return JSONResponse({"error": e.error_description}, status_code=400)
        except ValueError:  # bad signature, wrong project, expired token
            return JSONResponse({"error": "Couldn't verify your sign-in. Try again."}, status_code=400)
        return JSONResponse({"redirect": url})

    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True})

    kwargs = {
        "auth_server_provider": provider,
        "auth": AuthSettings(
            issuer_url=public_url,
            resource_server_url=f"{public_url}/mcp",
            validate_token_resource=True,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[SCOPE],
        ),
    }
    routes = [
        ("/login", ["GET"], login_page),
        ("/login/complete", ["POST"], login_complete),
        ("/healthz", ["GET"], health),
    ]
    return kwargs, routes
