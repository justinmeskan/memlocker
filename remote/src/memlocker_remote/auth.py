"""The OAuth server that stands between the internet and the vault.

    AI app --/authorize--> consent page --button--> GitHub, Google, ... --/callback--> AI app

The MCP library speaks the protocol (PKCE, client checks, metadata). This file decides:

- Only the owner gets in: with a one-time code shown on their own computer, or with an account
  that was linked from there. There is no "first one to sign in becomes the owner".
- Anyone can register an app, so an app gets nothing without a click on a page that names where
  the access goes, and only known hosts (claude.ai, ...) can receive it.
- The browser that clicked must be the one that comes back from the provider.
"""

from __future__ import annotations

import hmac
import html
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx2 as httpx
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from .providers import (
    PROVIDERS,
    Credentials,
    Identity,
    SignInFailed,
    authorize_url,
    fetch_identity,
)
from .store import Store, digest

SCOPE = "memory"
DEFAULT_APPS = frozenset({"claude.ai", "claude.com"})
LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
COOKIE = "__Host-memlocker"

MINUTE, HOUR, DAY = 60, 3600, 86400
CODE_TTL = 5 * MINUTE
SIGN_IN_TTL = 10 * MINUTE
ACCESS_TTL = HOUR
REFRESH_TTL = 30 * DAY
PAIR_TTL = HOUR
MAX_WAITING = 500
MAX_GUESSES = 10
ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # nothing that looks like something else


def new_pair_code(store: Store) -> str:
    """A code to type on the sign-in page. It works once. With 30**10 possible codes, guessing
    one within the hour that it lasts is hopeless, however fast the attacker's connection."""
    code = "".join(secrets.choice(ALPHABET) for _ in range(10))
    store.delete_kinds("pair")  # only the newest one counts
    store.put("pair", digest(code), {}, ttl=PAIR_TTL)
    return f"{code[:5]}-{code[5:]}"


@dataclass(slots=True)
class _Waiting:
    """A sign-in that has started and not finished. Kept in memory only."""

    client_id: str = ""
    params: AuthorizationParams | None = None  # None: the owner is linking an account
    link: str = ""  # digest of the link code
    only: str = ""  # link: the one provider it is for
    form: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    browser: str = ""  # digest of the cookie
    provider: str = ""
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    guesses: int = 0
    expires: float = field(default_factory=lambda: time.time() + SIGN_IN_TTL)


class Auth(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(
        self,
        store: Store,
        url: str,
        credentials: Mapping[str, Credentials],
        *,
        apps: frozenset[str] = DEFAULT_APPS,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.store = store
        self.url = url
        self.resource = f"{url}/mcp"
        self._credentials = credentials
        self._apps = apps
        self._http = http or httpx.AsyncClient(timeout=15)
        self._waiting: dict[str, _Waiting] = {}

    # --- apps -----------------------------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data = self.store.get("client", client_id)
        return None if data is None else OAuthClientInformationFull.model_validate(data)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = client_info.redirect_uris or []
        if not 1 <= len(uris) <= 10 or not all(self._may_receive(str(uri)) for uri in uris):
            raise RegistrationError(
                "invalid_redirect_uri",
                "This server does not know that app. Its owner can allow it with --allow-app.",
            )
        data = client_info.model_dump(mode="json", exclude_none=True)
        if len(repr(data)) > 8000:
            raise RegistrationError("invalid_client_metadata", "Too much metadata.")
        # Registration is open to everybody, so what nobody signs in with goes away by itself.
        self.store.put("client", client_info.client_id, data, ttl=DAY, grp="unused")
        self.store.trim("client", "unused", MAX_WAITING)

    def _may_receive(self, uri: str) -> bool:
        parts = urlsplit(uri)
        if parts.fragment or parts.username or parts.password:
            return False
        host = parts.hostname or ""
        if parts.scheme == "http":
            return host in LOOPBACK  # a program on the owner's own computer
        return parts.scheme == "https" and host in self._apps and parts.port in (None, 443)

    # --- signing in -----------------------------------------------------------------------

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        if params.resource and params.resource.rstrip("/") not in (self.resource, self.url):
            raise AuthorizeError("invalid_target", "That is another server.")
        if not self._may_receive(str(params.redirect_uri)):  # the allowed hosts may have changed
            raise AuthorizeError("unauthorized_client", "This app is no longer allowed.")
        return self._begin(_Waiting(client_id=client.client_id, params=params))

    def _begin(self, waiting: _Waiting) -> str:
        now = time.time()
        self._waiting = {k: w for k, w in self._waiting.items() if w.expires > now}
        while len(self._waiting) >= MAX_WAITING:
            del self._waiting[next(iter(self._waiting))]
        key = secrets.token_urlsafe(32)
        self._waiting[key] = waiting
        return f"{self.url}/signin?request={key}"

    def _find(self, key: str | None) -> _Waiting | None:
        waiting = self._waiting.get(key or "")
        return waiting if waiting and waiting.expires > time.time() else None

    async def link_page(self, request: Request) -> Response:
        """The address that `memlocker-remote link` prints."""
        code = digest(request.query_params.get("code", ""))
        wanted = self.store.get("link", code)
        if wanted is None:
            return _page("This link was used or is too old. Make a new one.", status=400)
        return _redirect(self._begin(_Waiting(link=code, only=wanted["provider"])))

    async def signin_page(self, request: Request) -> Response:
        key = request.query_params.get("request", "")
        waiting = self._find(key)
        if waiting is None:
            return _page("This sign-in is too old. Start again from your AI app.", status=400)
        cookie = request.cookies.get(COOKIE) or secrets.token_urlsafe(32)
        names = [k for k in self._credentials if waiting.only in ("", k)]
        if waiting.params is None:
            text = "Link an account, so that you can sign in with it from now on."
        else:
            client = await self.get_client(waiting.client_id)
            name = ((client.client_name if client else None) or "An app")[:60]
            target = urlsplit(str(waiting.params.redirect_uri)).netloc
            text = (
                f"<strong>{html.escape(name)}</strong> asks to use your memories. "
                f"Access goes to <strong>{html.escape(target)}</strong>.</p>"
                "<p>Continue only if you started this yourself, just now. "
                "If somebody sent you here, close this page."
            )
        buttons = "".join(
            f'<button name="provider" value="{k}">Continue with {PROVIDERS[k].name}</button>'
            for k in names
        )
        form = (
            "<form method=post action=/signin>"
            f'<input type=hidden name=request value="{html.escape(key)}">'
            f'<input type=hidden name=form value="{waiting.form}">'
        )
        if waiting.params is not None:
            text += (
                f"</p>{form}<label>One-time code from your computer"
                "<input name=code required maxlength=20 autocomplete=one-time-code "
                "autocapitalize=characters spellcheck=false placeholder=ABCDE-FGHJK></label>"
                "<button>Allow</button></form>"
                "<p><small>No code? On your computer, run: memlocker-remote code</small>"
            )
        if buttons:
            text += f"</p>{form}{buttons}</form><p>"
        response = _page(text)
        response.set_cookie(
            COOKIE, cookie, max_age=SIGN_IN_TTL, secure=True, httponly=True, samesite="lax"
        )
        return response

    async def signin_submit(self, request: Request) -> Response:
        form = await request.form(max_files=0, max_fields=5)
        key, provider_key = str(form.get("request", "")), str(form.get("provider", ""))
        waiting = self._find(key)
        cookie = request.cookies.get(COOKIE)
        if (
            waiting is None
            or not cookie
            or not hmac.compare_digest(str(form.get("form", "")).encode(), waiting.form.encode())
        ):
            return _page("That did not work. Start again from your AI app.", status=400)
        if "code" in form and waiting.params is not None:
            return await self._pair(key, waiting, waiting.params, str(form["code"]))
        if provider_key not in self._credentials or waiting.only not in ("", provider_key):
            return _page("That did not work. Start again from your AI app.", status=400)
        # A new state for every attempt: the one in the page's address is not a secret.
        del self._waiting[key]
        waiting.browser, waiting.provider = digest(cookie), provider_key
        state = secrets.token_urlsafe(32)
        self._waiting[state] = waiting
        return _redirect(
            authorize_url(
                PROVIDERS[provider_key],
                self._credentials[provider_key],
                self.callback_url(provider_key),
                state,
                waiting.verifier,
            )
        )

    async def _pair(
        self, key: str, waiting: _Waiting, params: AuthorizationParams, typed: str
    ) -> Response:
        code = "".join(c for c in typed.upper() if c in ALPHABET)
        if self.store.take("pair", digest(code)) is None:
            waiting.guesses += 1
            if waiting.guesses >= MAX_GUESSES:
                del self._waiting[key]
            return _page(
                "That code is wrong, was used, or is over an hour old. Go back to try again. "
                "To get a new one, run this on your computer: memlocker-remote code",
                status=400,
            )
        del self._waiting[key]
        client = await self.get_client(waiting.client_id)
        name = f"{((client.client_name if client else None) or 'app')[:60]}, with a code"
        identity = Identity("code", secrets.token_hex(4), name)
        self.store.put("identity", identity.subject, {"name": identity.name})
        return self._grant(waiting, params, identity)

    def callback_url(self, provider: str) -> str:
        return f"{self.url}/callback/{provider}"

    async def callback(self, request: Request) -> Response:
        state = request.query_params.get("state", "")
        provider_key = request.path_params["provider"]
        waiting = self._find(state)
        cookie = request.cookies.get(COOKIE, "")
        if (
            waiting is None
            or waiting.provider != provider_key
            or not hmac.compare_digest(digest(cookie), waiting.browser)
        ):
            return _page("This sign-in did not start in this browser. Start again.", status=400)
        del self._waiting[state]  # one try
        code = request.query_params.get("code")
        if not code:
            return self._refuse(waiting, "The sign-in was cancelled.")
        try:
            identity = await fetch_identity(
                self._http,
                PROVIDERS[provider_key],
                self._credentials[provider_key],
                redirect_uri=self.callback_url(provider_key),
                code=code,
                verifier=waiting.verifier,
            )
        except SignInFailed as exc:
            return self._refuse(waiting, str(exc))
        if waiting.params is None:
            return self._link(waiting, identity)
        if self.store.get("identity", identity.subject) is None:
            return self._refuse(waiting, "This account is not linked to this vault.")
        return self._grant(waiting, waiting.params, identity)

    def _link(self, waiting: _Waiting, identity: Identity) -> Response:
        if self.store.take("link", waiting.link) is None:
            return _page("This link was used or is too old. Make a new one.", status=400)
        self.store.put("identity", identity.subject, {"name": identity.name})
        return _page(
            f"Linked {PROVIDERS[identity.provider].name} account "
            f"<strong>{html.escape(identity.name)}</strong>. You can close this page."
        )

    def _refuse(self, waiting: _Waiting, reason: str) -> Response:
        if waiting.params is None:
            return _page(html.escape(reason), status=403)
        return _redirect(
            construct_redirect_uri(
                str(waiting.params.redirect_uri),
                error="access_denied",
                error_description=reason,
                state=waiting.params.state,
            )
        )

    def _grant(
        self, waiting: _Waiting, params: AuthorizationParams, identity: Identity
    ) -> Response:
        code = secrets.token_urlsafe(32)
        granted = AuthorizationCode(
            code="",  # only its digest is kept
            scopes=[SCOPE],
            expires_at=time.time() + CODE_TTL,
            client_id=waiting.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self.resource,
            subject=identity.subject,
        )
        self.store.put("code", digest(code), granted.model_dump(mode="json"), ttl=CODE_TTL)
        return _redirect(
            construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)
        )

    # --- tokens ---------------------------------------------------------------------------

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        data = self.store.get("code", digest(authorization_code))
        if data is None or data["client_id"] != client.client_id:
            return None
        return AuthorizationCode.model_validate({**data, "code": authorization_code})

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if self.store.take("code", digest(authorization_code.code)) is None:
            raise TokenError("invalid_grant", "This code was already used.")
        subject = authorization_code.subject or ""
        return self._issue(client, subject, family=secrets.token_hex(16))

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        data = self.store.get("refresh", digest(refresh_token))
        if data is None or data["client_id"] != client.client_id or not self._linked(data):
            return None
        if data["used"]:
            # Two parties hold this token, so one of them stole it. Sign both out.
            self.store.delete_group(data["family"])
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=client.client_id,
            scopes=[SCOPE],
            resource=self.resource,
            subject=data["subject"],
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        key = digest(refresh_token.token)
        data = self.store.take("refresh", key)
        if data is None or data["used"]:
            raise TokenError("invalid_grant", "This refresh token was already used.")
        family = data["family"]
        self.store.put("refresh", key, {**data, "used": True}, ttl=REFRESH_TTL, grp=family)
        return self._issue(client, data["subject"], family=family)

    def _issue(self, client: OAuthClientInformationFull, subject: str, family: str) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        data = {"client_id": client.client_id, "subject": subject, "family": family}
        self.store.put("access", digest(access), data, ttl=ACCESS_TTL, grp=family)
        self.store.put(
            "refresh", digest(refresh), {**data, "used": False}, ttl=REFRESH_TTL, grp=family
        )
        record = client.model_dump(mode="json", exclude_none=True)
        self.store.put("client", client.client_id, record, ttl=2 * REFRESH_TTL, grp="used")
        return OAuthToken(
            access_token=access, expires_in=ACCESS_TTL, refresh_token=refresh, scope=SCOPE
        )

    def _linked(self, data: Mapping[str, str]) -> bool:
        return self.store.get("identity", data["subject"]) is not None

    async def load_access_token(self, token: str) -> AccessToken | None:
        data = self.store.get("access", digest(token))
        if data is None or not self._linked(data):
            return None
        return AccessToken(
            token=token,
            client_id=data["client_id"],
            scopes=[SCOPE],
            resource=self.resource,
            subject=data["subject"],
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        for kind in ("access", "refresh"):
            if data := self.store.get(kind, digest(token.token)):
                self.store.delete_group(data["family"])


_STYLE = (
    "body{font:17px/1.5 system-ui;max-width:26rem;margin:12vh auto;padding:0 1.2rem;"
    "color-scheme:light dark}button{display:block;width:100%;margin:.6rem 0;padding:.8rem;"
    "font:inherit;border:1px solid #8888;border-radius:.6rem;cursor:pointer}"
    "input:not([type=hidden]){display:block;box-sizing:border-box;width:100%;margin:.4rem 0;"
    "padding:.8rem;font:1.3rem ui-monospace,monospace;text-align:center;border:1px solid #8888;"
    "border-radius:.6rem}"
)
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


def _page(body: str, *, status: int = 200) -> HTMLResponse:
    """`body` is HTML: escape whatever came from outside before it gets here."""
    return HTMLResponse(
        "<!doctype html><html lang=en><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width"><title>memlocker</title>'
        f"<style>{_STYLE}</style><h1>memlocker</h1><p>{body}</p></html>",
        status_code=status,
        headers=_HEADERS,
    )


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(
        url,
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
