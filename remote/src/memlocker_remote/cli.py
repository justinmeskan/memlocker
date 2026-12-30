"""The commands of memlocker-remote."""

from __future__ import annotations

import argparse
import getpass
import os
import secrets
import socket
import sqlite3
import sys
import time
from collections.abc import Sequence

import httpx2 as httpx
from memlocker import keys
from memlocker.errors import MemlockerError
from memlocker.vault import Vault

from . import service, tailscale
from .auth import DEFAULT_APPS, SIGN_IN_TTL, Auth, new_pair_code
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


def _yes(question: str, *, assume: bool, default: bool = True) -> bool:
    if assume:
        return True
    answer = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().casefold()
    return default if not answer else answer in ("y", "yes")


def cmd_setup(args: argparse.Namespace, store: Store) -> None:
    """Everything, from nothing to a working address. Running it again is safe."""
    if sys.platform not in ("darwin", "linux"):
        raise MemlockerError("This works on macOS and Linux only, for now.")
    print("This lets Claude on your phone use the memories on this computer.")
    print("It puts a sign-in page on the internet, and only your one-time code opens it.")
    print("It is new, and no outside security expert has checked it yet.")
    if not _yes("Continue?", assume=args.yes, default=False):
        print("Nothing was changed.")
        return

    print("\nStep 1 of 4: your vault")
    _check_vault()
    print("  Found, and unlocked.")

    print("\nStep 2 of 4: Tailscale, which gives this computer a safe address")
    command = tailscale.find()
    if command is None:
        if not _yes("  Install Tailscale? It is free.", assume=args.yes):
            raise MemlockerError("Tailscale is needed for this. Nothing was opened.")
        tailscale.install()
        command = tailscale.find()
        if command is None:
            raise MemlockerError("Tailscale was not found after installing it. Run this again.")
    tailscale.sign_in(command)
    url = tailscale.address(command)
    _close_own_funnel(store)  # from an earlier setup; it opens again when the server answers
    if taken := tailscale.targets(command):
        raise MemlockerError(
            f"{url} already leads to {', '.join(taken.values())}, and I will not take it over. "
            "To see what that is, run: tailscale serve status"
        )
    print(f"  Signed in. Your address: {url}")

    print("\nStep 3 of 4: the memlocker server")
    keep_awake = sys.platform == "darwin" and _yes(
        "  Keep this Mac awake while it is plugged in? Your phone needs that.", assume=args.yes
    )
    store.put("setting", "url", {"value": url})
    store.put("setting", "port", {"value": args.port})
    _start_server(args, url, keep_awake=keep_awake)
    print("  Running, and it starts by itself when you log in.")

    print("\nStep 4 of 4: opening the address")
    print("  If a page opens, click the button there to allow Funnel.")
    tailscale.open_funnel(command, args.port)
    if _answers(url, url, seconds=60):
        print("  It works.")
    else:
        print("  Not reachable yet. A new address can take 10 minutes to start working.")

    code = new_pair_code(store)
    print("\nDone. Now in Claude, on your phone or the web:")
    print("  1. Go to Customize > Connectors, and add a custom connector.")
    print(f"  2. Its address:    {url}/mcp")
    print(f"  3. Your code:      {code}   (works once, for one hour)")
    print("\nNever give the code to anybody. For a new one: memlocker-remote code")
    print("To switch it all off: memlocker-remote stop")


def _start_server(args: argparse.Namespace, url: str, *, keep_awake: bool) -> None:
    service.stop()
    _check_port(args.port)
    arguments = ["--port", str(args.port)]
    if args.space:
        arguments += ["--space", args.space]
    if args.read_only:
        arguments += ["--read-only"]
    service.start(arguments, keep_awake=keep_awake)
    if not _answers(f"http://127.0.0.1:{args.port}", url, seconds=20):
        service.stop()
        raise MemlockerError(f"The server did not start. Look in {service.log_path()}.")


def _close_own_funnel(store: Store) -> None:
    command = tailscale.find()
    saved = store.get("setting", "port")
    if command and saved and tailscale.is_ours(command, saved["value"]):
        tailscale.close_funnel(command)


def _check_vault() -> None:
    if os.environ.get(keys.PASSPHRASE_ENV):
        raise MemlockerError(
            f"{keys.PASSPHRASE_ENV} is set, and I will not write your passphrase into a settings "
            "file. Run `memlocker-remote serve` yourself, behind a tunnel of your choice."
        )
    try:
        with Vault() as vault:
            keys.unlock(vault)
    except MemlockerError as exc:
        raise MemlockerError(f"{exc} Then run this again.") from exc


def _check_port(port: int) -> None:
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise MemlockerError(
                f"Another program uses port {port}. Add --port with another number."
            ) from None


def _answers(base: str, url: str, *, seconds: int) -> bool:
    """Whether our own server, and not some other one, answers there."""
    host = url.removeprefix("https://")
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            reply = httpx.get(
                f"{base}/.well-known/oauth-protected-resource/mcp",
                headers={"Host": host},
                timeout=5,
                trust_env=base == url,  # a proxy has no business on the way to this computer
            )
            if reply.status_code == 200 and reply.json().get("resource") == f"{url}/mcp":
                return True
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(0.5)
    return False


def cmd_code(_: argparse.Namespace, store: Store) -> None:
    print(f"Connector address:  {_url(store)}/mcp")
    print(f"One-time code:      {new_pair_code(store)}   (works once, for one hour)")
    print("Never give it to anybody.")


def cmd_stop(_: argparse.Namespace, store: Store) -> None:
    service.stop()  # first, so that nothing answers even if the next step fails
    _signout(store)
    _close_own_funnel(store)
    print("Off. Every app is signed out, and your memories are untouched.")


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


def _signout(store: Store) -> None:
    store.delete_kinds("code", "access", "refresh", "client", "pair", "link")
    for subject in store.all("identity"):
        if subject.startswith("code:"):  # a code works once, so nobody can come back as this
            store.delete("identity", subject)


def cmd_signout(_: argparse.Namespace, store: Store) -> None:
    _signout(store)
    print("Every app is signed out.")


def cmd_serve(args: argparse.Namespace, store: Store) -> None:
    import uvicorn

    from .app import build_app

    url = _url(store)
    credentials = {k: c for k in PROVIDERS if (c := load_credentials(k))}
    auth = Auth(store, url, credentials, apps=DEFAULT_APPS | {a.lower() for a in args.allow_app})
    app = build_app(auth, only_space=args.space, read_only=args.read_only)
    print(f"Sign-in: {', '.join(['one-time code', *(PROVIDERS[k].name for k in credentials)])}")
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

    sub = command("setup", cmd_setup, "Set up everything: start here")
    sub.add_argument("--port", type=int, default=8765)
    sub.add_argument("--space", help="only show this space")
    sub.add_argument("--read-only", action="store_true", help="do not let apps write")
    sub.add_argument("--yes", action="store_true", help="ask nothing, and accept everything")
    command("code", cmd_code, "Show a new one-time code, to connect another app")
    command("stop", cmd_stop, "Switch it all off")
    command("url", cmd_url, "Set the address of your own tunnel").add_argument("url")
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
