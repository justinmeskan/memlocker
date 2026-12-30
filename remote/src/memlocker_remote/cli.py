"""The commands of memlocker-remote."""

from __future__ import annotations

import argparse
import getpass
import secrets
import sqlite3
import sys
from collections.abc import Sequence

from memlocker.errors import MemlockerError

from .auth import DEFAULT_APPS, SIGN_IN_TTL, Auth
from .providers import (
    PROVIDERS,
    Credentials,
    delete_credentials,
    load_credentials,
    save_credentials,
)
from .store import Store, digest


def _url(store: Store) -> str:
    saved = store.get("setting", "url")
    if saved is None:
        raise MemlockerError("First tell me your address: memlocker-remote url https://...")
    return str(saved["value"])


def cmd_url(args: argparse.Namespace, store: Store) -> None:
    from .app import check_url

    url = check_url(args.url)
    store.put("setting", "url", {"value": url})
    print(f"Saved. In your AI app, the connector's address is {url}/mcp")


def cmd_add(args: argparse.Namespace, store: Store) -> None:
    provider = PROVIDERS[args.provider]
    print(f"1. Create an OAuth app (type: web) at {provider.console}")
    print(f"2. Give it this callback address: {_url(store)}/callback/{provider.key}")
    if provider.key == "x":
        print("   X charges for its API, so this needs a developer account with credits.")
    client_id = input("3. Paste its client ID: ").strip()
    client_secret = getpass.getpass("4. Paste its client secret (it stays hidden): ").strip()
    if not client_id or not client_secret:
        raise MemlockerError("Both are needed. Nothing was saved.")
    save_credentials(provider.key, Credentials(client_id, client_secret))
    print(
        f"Saved in your system keychain. Next, with the server running:\n"
        f"  memlocker-remote link {provider.key}"
    )


def cmd_remove(args: argparse.Namespace, _: Store) -> None:
    delete_credentials(args.provider)
    print(f"Removed {PROVIDERS[args.provider].name}. Restart the server.")


def cmd_link(args: argparse.Namespace, store: Store) -> None:
    if load_credentials(args.provider) is None:
        raise MemlockerError(f"First run: memlocker-remote add {args.provider}")
    code = secrets.token_urlsafe(32)
    store.put("link", digest(code), {"provider": args.provider}, ttl=SIGN_IN_TTL)
    print("Open this in your browser within 10 minutes. It works once. Show it to nobody:\n")
    print(f"  {_url(store)}/link?code={code}")


def cmd_accounts(_: argparse.Namespace, store: Store) -> None:
    accounts = store.all("identity")
    for subject, data in accounts.items():
        print(f"{subject}  ({data['name']})")
    if not accounts:
        print("No account is linked, so nobody can sign in.")


def cmd_unlink(args: argparse.Namespace, store: Store) -> None:
    if not store.delete("identity", args.account):
        raise MemlockerError("No such account. See: memlocker-remote accounts")
    for kind in ("code", "access", "refresh"):  # linking it again must not revive these
        for key, data in store.all(kind).items():
            if data["subject"] == args.account:
                store.delete(kind, key)
    print("Unlinked. Apps that signed in with it lost access.")


def cmd_signout(_: argparse.Namespace, store: Store) -> None:
    store.delete_kinds("code", "access", "refresh", "client")
    print("Every app is signed out.")


def cmd_serve(args: argparse.Namespace, store: Store) -> None:
    import uvicorn

    from .app import build_app

    url = _url(store)
    credentials = {k: c for k in PROVIDERS if (c := load_credentials(k))}
    if not credentials:
        raise MemlockerError("No sign-in is set up. Run: memlocker-remote add github")
    auth = Auth(store, url, credentials, apps=DEFAULT_APPS | {a.lower() for a in args.allow_app})
    app = build_app(auth, only_space=args.space, read_only=args.read_only)
    print(f"Sign-in: {', '.join(PROVIDERS[k].name for k in credentials)}")
    print(f"Point your tunnel for {url} at http://127.0.0.1:{args.port}")
    # Loopback only: the tunnel adds HTTPS. No access log, because addresses contain codes.
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        log_level="warning",
        proxy_headers=False,
        server_header=False,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="memlocker-remote", description=__doc__)
    commands = parser.add_subparsers(required=True, metavar="command")

    def command(name: str, run: object, text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(run=run)
        return sub

    command("url", cmd_url, "Set the public https address of your tunnel").add_argument("url")
    for name, run, text in (
        ("add", cmd_add, "Set up sign-in with a provider"),
        ("remove", cmd_remove, "Forget a provider's client ID and secret"),
        ("link", cmd_link, "Let one of your accounts in"),
    ):
        command(name, run, text).add_argument("provider", choices=PROVIDERS)
    command("accounts", cmd_accounts, "List the accounts that may sign in")
    command("unlink", cmd_unlink, "Keep an account out from now on").add_argument("account")
    command("signout", cmd_signout, "Sign every app out")
    sub = command("serve", cmd_serve, "Run the server")
    sub.add_argument("--port", type=int, default=8765)
    sub.add_argument("--space", help="only show this space")
    sub.add_argument("--read-only", action="store_true", help="do not let apps write")
    sub.add_argument(
        "--allow-app",
        action="append",
        default=[],
        metavar="HOST",
        help="also let apps at this host connect (claude.ai and claude.com always may)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        store = Store()
        try:
            args.run(args, store)
        finally:
            store.close()
    except (MemlockerError, OSError, sqlite3.Error) as exc:
        print(f"memlocker-remote: {exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        return 130
    return 0
