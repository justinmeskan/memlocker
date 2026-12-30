"""Sign-in with GitHub, Google, Facebook and X.

All we want from them is one thing: a stable account id. Never an e-mail address or a user name,
because those can change hands. Their tokens are used once and thrown away.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import dataclass
from urllib.parse import quote, urlencode

import httpx2 as httpx
import keyring
from keyring.errors import KeyringError, PasswordDeleteError
from memlocker.errors import MemlockerError
from memlocker.keys import _is_safe_backend

KEYRING_SERVICE = "memlocker-remote"


@dataclass(frozen=True, slots=True)
class Provider:
    key: str
    name: str
    authorize_url: str
    token_url: str
    user_url: str
    id_path: tuple[str, ...]
    name_path: tuple[str, ...]
    scope: str
    console: str  # where the user registers their own OAuth app
    pkce: bool = True
    basic_auth: bool = False  # send the client secret in a header instead of the body


PROVIDERS = {
    p.key: p
    for p in (
        Provider(
            key="github",
            name="GitHub",
            authorize_url="https://github.com/login/oauth/authorize",
            token_url="https://github.com/login/oauth/access_token",  # noqa: S106
            user_url="https://api.github.com/user",
            id_path=("id",),
            name_path=("login",),
            scope="",  # no permissions at all; the id is public
            console="https://github.com/settings/developers",
        ),
        Provider(
            key="google",
            name="Google",
            authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
            token_url="https://oauth2.googleapis.com/token",  # noqa: S106
            user_url="https://openidconnect.googleapis.com/v1/userinfo",
            id_path=("sub",),
            name_path=("name",),
            scope="openid profile",
            console="https://console.cloud.google.com/auth/clients",
        ),
        Provider(
            key="facebook",
            name="Facebook",
            authorize_url="https://www.facebook.com/v25.0/dialog/oauth",
            token_url="https://graph.facebook.com/v25.0/oauth/access_token",  # noqa: S106
            user_url="https://graph.facebook.com/v25.0/me?fields=id,name",
            id_path=("id",),
            name_path=("name",),
            scope="public_profile",
            console="https://developers.facebook.com/apps",
            pkce=False,  # their documentation of this flow does not mention it
        ),
        Provider(
            key="x",
            name="X",
            authorize_url="https://x.com/i/oauth2/authorize",
            token_url="https://api.x.com/2/oauth2/token",  # noqa: S106
            user_url="https://api.x.com/2/users/me",
            id_path=("data", "id"),
            name_path=("data", "username"),
            scope="users.read tweet.read",  # X insists on the second one to show who you are
            console="https://console.x.com",
            basic_auth=True,
        ),
    )
}


@dataclass(frozen=True, slots=True)
class Credentials:
    client_id: str
    client_secret: str


@dataclass(frozen=True, slots=True)
class Identity:
    provider: str
    id: str
    name: str  # for display only

    @property
    def subject(self) -> str:
        return f"{self.provider}:{self.id}"


class SignInFailed(Exception):
    """The provider did not tell us who this is."""


# --- the client id and secret of the user's own OAuth app -------------------------------------


def load_credentials(key: str) -> Credentials | None:
    prefix = f"MEMLOCKER_{key.upper()}"
    client_id = os.environ.get(f"{prefix}_CLIENT_ID")
    client_secret = os.environ.get(f"{prefix}_CLIENT_SECRET")
    if client_id and client_secret:
        return Credentials(client_id, client_secret)
    try:
        stored = keyring.get_password(KEYRING_SERVICE, key)
    except KeyringError:
        return None
    return Credentials(**json.loads(stored)) if stored else None


def save_credentials(key: str, credentials: Credentials) -> None:
    if not _is_safe_backend():
        raise MemlockerError(
            "No secure system keychain was found. Set "
            f"MEMLOCKER_{key.upper()}_CLIENT_ID and _CLIENT_SECRET in the environment instead."
        )
    value = json.dumps(
        {"client_id": credentials.client_id, "client_secret": credentials.client_secret}
    )
    try:
        keyring.set_password(KEYRING_SERVICE, key, value)
    except KeyringError as exc:
        raise MemlockerError(f"The system keychain refused to store the secret: {exc}") from exc


def delete_credentials(key: str) -> None:
    try:
        keyring.delete_password(KEYRING_SERVICE, key)
    except PasswordDeleteError:
        pass  # it was not there
    except KeyringError as exc:
        raise MemlockerError(f"The system keychain did not delete the secret: {exc}") from exc


# --- the flow ---------------------------------------------------------------------------------


def challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def authorize_url(
    provider: Provider, credentials: Credentials, redirect_uri: str, state: str, verifier: str
) -> str:
    query = {
        "response_type": "code",
        "client_id": credentials.client_id,
        "redirect_uri": redirect_uri,
        "state": state,
    }
    if provider.scope:
        query["scope"] = provider.scope
    if provider.pkce:
        query |= {"code_challenge": challenge(verifier), "code_challenge_method": "S256"}
    return f"{provider.authorize_url}?{urlencode(query, quote_via=quote)}"


def _dig(data: object, path: tuple[str, ...]) -> str:
    for step in path:
        data = data.get(step) if isinstance(data, dict) else None
    # GitHub's id is a number. bool is an int in Python, so name the types that are wanted.
    return str(data) if type(data) in (str, int) else ""


async def fetch_identity(
    http: httpx.AsyncClient,
    provider: Provider,
    credentials: Credentials,
    *,
    redirect_uri: str,
    code: str,
    verifier: str,
) -> Identity:
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
    headers = {"Accept": "application/json", "User-Agent": "memlocker-remote"}
    if provider.pkce:
        form["code_verifier"] = verifier
    token_headers = dict(headers)
    if provider.basic_auth:
        pair = (
            f"{quote(credentials.client_id, safe='')}:{quote(credentials.client_secret, safe='')}"
        )
        token_headers["Authorization"] = f"Basic {base64.b64encode(pair.encode()).decode()}"
    else:
        form |= {"client_id": credentials.client_id, "client_secret": credentials.client_secret}
    try:
        reply = await http.post(provider.token_url, data=form, headers=token_headers)
        token = _dig(reply.json(), ("access_token",)) if reply.status_code == 200 else ""
        if not token:  # GitHub reports errors with status 200
            raise SignInFailed(f"{provider.name} did not accept the sign-in.")
        reply = await http.get(
            provider.user_url, headers={**headers, "Authorization": f"Bearer {token}"}
        )
        user = reply.json() if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError) as exc:
        # The cause can hold a secret in its request, so it is not chained.
        raise SignInFailed(
            f"{provider.name} could not be reached ({type(exc).__name__})."
        ) from None
    account = _dig(user, provider.id_path)
    if not account:
        raise SignInFailed(f"{provider.name} did not say which account this is.")
    return Identity(provider.key, account, _dig(user, provider.name_path) or account)
