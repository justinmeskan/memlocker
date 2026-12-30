"""Puts the memlocker tools on HTTP, behind the sign-in of auth.py."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from mcp.server import MCPServer
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from memlocker.errors import MemlockerError
from memlocker.server import INSTRUCTIONS, build_server
from pydantic import AnyHttpUrl, ConfigDict, TypeAdapter
from starlette.applications import Starlette

from .auth import SCOPE, Auth


def check_url(url: str) -> str:
    parts = urlsplit(url.strip().rstrip("/"))
    if parts.scheme != "https" or not parts.hostname or parts.path or parts.query or parts.username:
        raise MemlockerError("Give the public address like this: https://mem.example.com")
    return f"https://{parts.netloc.lower()}"


def _exact(url: str) -> AnyHttpUrl:
    """Without the slash that AnyHttpUrl() would add: OAuth clients compare these as strings."""
    config = ConfigDict(url_preserve_empty_path=True)
    return TypeAdapter(AnyHttpUrl, config=config).validate_python(url)


def build_app(
    auth: Auth, path: Path | None = None, *, only_space: str | None = None, read_only: bool = False
) -> Starlette:
    mcp = MCPServer(
        "memlocker",
        instructions=INSTRUCTIONS,
        auth_server_provider=auth,
        auth=AuthSettings(
            issuer_url=_exact(auth.url),
            resource_server_url=_exact(auth.resource),
            validate_token_resource=True,
            required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
        ),
    )
    build_server(path, only_space=only_space, read_only=read_only, mcp=mcp)
    mcp.custom_route("/link", methods=["GET"])(auth.link_page)
    mcp.custom_route("/signin", methods=["GET"])(auth.signin_page)
    mcp.custom_route("/signin", methods=["POST"])(auth.signin_submit)
    mcp.custom_route("/callback/{provider}", methods=["GET"])(auth.callback)
    return mcp.streamable_http_app(
        transport_security=TransportSecuritySettings(
            allowed_hosts=[urlsplit(auth.url).netloc], allowed_origins=[auth.url]
        )
    )
