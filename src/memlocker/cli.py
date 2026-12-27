"""The command line: everything an AI app can do with your memories, you can do yourself."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__, apps, crypto, keys
from .errors import MemlockerError, VaultLocked
from .sync import HEADER_FILE, FolderTransport, read_remote_header, sync
from .vault import DEFAULT_SPACE, Memory, Vault, default_path


def _ask(prompt: str) -> str:
    return os.environ.get(keys.PASSPHRASE_ENV) or getpass.getpass(f"{prompt}: ")


def _ask_new(prompt: str = "New passphrase") -> str:
    # Never taken from the environment: that variable holds the current passphrase.
    first = getpass.getpass(f"{prompt}: ")
    crypto.check_passphrase(first)
    if getpass.getpass("Repeat it: ") != first:
        raise MemlockerError("The two passphrases differ. Nothing was changed.")
    return first


def _open(*, unlock: bool = True) -> Vault:
    vault = Vault()
    if unlock:
        try:
            keys.unlock(vault)
        except VaultLocked:
            vault.unlock_with_passphrase(_ask("Passphrase"))
    return vault


def _remember(vault: Vault) -> bool:
    try:
        keys.remember(vault)
        print("Unlocked. AI apps on this device can use the vault until `memlocker lock`.")
        return True
    except MemlockerError as exc:
        print(f"Note: {exc}", file=sys.stderr)
        return False


def _show(memories: Sequence[Memory]) -> None:
    for memory in memories:
        marks = [memory.space, *(f"#{tag}" for tag in memory.tags)]
        if memory.pinned:
            marks.append("pinned")
        print(f"{memory.id}  {memory.updated_at[:10]}  [{', '.join(marks)}]")
        print(f"    {memory.content.replace(chr(10), chr(10) + '    ')}")
    if not memories:
        print("No memories found.")


def _yes(question: str, *, assume: bool) -> bool:
    if assume:
        return True
    return input(f"{question} [Y/n] ").strip().casefold() in ("", "y", "yes")


def cmd_setup(args: argparse.Namespace) -> None:
    """Everything a new user needs. Running it again is safe and repairs what is missing."""
    folder = Path(args.sync).expanduser().resolve() if args.sync else None
    if folder:
        folder.mkdir(parents=True, exist_ok=True)

    print("Step 1 of 3: your vault")
    if default_path().exists():
        print(f"  You already have one: {default_path()}")
        vault = _open()
    elif folder and (folder / HEADER_FILE).exists():
        print("  Found the vault of your other device.")
        vault = Vault.join(read_remote_header(FolderTransport(folder)), _ask("  Its passphrase"))
    else:
        vault = _setup_new_vault(args.yes)
    with vault:
        unlocked = _remember(vault)

        print("\nStep 2 of 3: your AI apps")
        connected = _connect(args.yes)

        print("\nStep 3 of 3: your other devices")
        if folder:
            report = sync(vault, FolderTransport(folder))
            vault.set_meta("sync_folder", str(folder))
            print(f"  Synced with {folder}: sent {report.sent}, received {report.received}.")
        else:
            print("  Skipped. To add them later: memlocker setup --sync <shared folder>")

    if not unlocked:
        raise MemlockerError(
            "Almost done, but AI apps cannot open the vault yet: see the note above."
        )
    print("\nDone.")
    if connected:
        print(f"Restart {', '.join(connected)}, then try saying:")
        print('  "Remember that I like short answers."')


def _setup_new_vault(assume_yes: bool) -> Vault:
    passphrase = os.environ.get(keys.PASSPHRASE_ENV)
    suggested = None
    if not passphrase and not assume_yes:
        print("  Choose a passphrase of 12 or more characters, or just press Enter to get one.")
        first = getpass.getpass("  Passphrase: ")
        if first:
            crypto.check_passphrase(first)
            if getpass.getpass("  Repeat it: ") != first:
                raise MemlockerError("The two passphrases differ. Run the command again.")
            passphrase = first
    if not passphrase:
        passphrase = suggested = crypto.suggest_passphrase()
    vault, recovery = Vault.create(passphrase)
    print("\n  +-- WRITE THIS DOWN, on paper. It is shown only once. -----------")
    if suggested:
        print(f"  |  Passphrase:    {suggested}")
    print(f"  |  Recovery key:  {recovery}")
    print("  +-- Lose both, and nobody can get your memories back. -----------\n")
    if not assume_yes:
        input("  Press Enter when you have written it down. ")
    return vault


def _connect(assume_yes: bool) -> list[str]:
    found = apps.installed_apps()
    if not found:
        print("  No AI app that I know was found. After installing one, run this again.")
        print("  For any other app, `memlocker config` shows what to paste.")
        return []
    if not _yes(f"  Connect {', '.join(app.name for app in found)}?", assume=assume_yes):
        return []
    connected = []
    for app in found:
        try:
            app.connect()
        except (MemlockerError, OSError) as exc:
            print(f"  {app.name}: not connected. {exc}")
        else:
            print(f"  {app.name}: connected")
            connected.append(app.name)
    return connected


def cmd_disconnect(_: argparse.Namespace) -> None:
    for app in apps.installed_apps():
        try:
            app.disconnect()
        except (MemlockerError, OSError) as exc:
            print(f"{app.name}: {exc}")
        else:
            print(f"{app.name}: disconnected")
    print("Your memories are untouched.")


def cmd_init(_: argparse.Namespace) -> None:
    path = default_path()
    if path.exists():
        raise MemlockerError(f"A vault already exists at {path}.")
    passphrase = os.environ.get(keys.PASSPHRASE_ENV) or _ask_new("Choose a passphrase")
    vault, recovery = Vault.create(passphrase)
    with vault:
        print(f"Created {vault.path}\n")
        print(f"Recovery key:  {recovery}\n")
        print("Write it down and keep it offline. It is shown only once. If you lose both it and")
        print("your passphrase, nobody can recover your memories.\n")
        _remember(vault)
    print("Next: `memlocker config` shows how to connect your AI apps.")


def cmd_unlock(_: argparse.Namespace) -> None:
    with _open(unlock=False) as vault:
        vault.unlock_with_passphrase(_ask("Passphrase"))
        keys.remember(vault)
    print("Unlocked. AI apps on this device can use the vault until `memlocker lock`.")


def cmd_lock(_: argparse.Namespace) -> None:
    with _open(unlock=False) as vault:
        try:
            keys.forget(vault)
        finally:
            vault.lock()
    print("Locked.")


def cmd_status(_: argparse.Namespace) -> None:
    with _open(unlock=False) as vault:
        print(f"Vault:   {vault.path}")
        try:
            keys.unlock(vault)
            memories = vault.memories()
            spaces = sorted({memory.space for memory in memories})
            print(f"State:   unlocked\nHolds:   {len(memories)} memories")
            print(f"Spaces:  {', '.join(spaces) or '-'}")
        except VaultLocked:
            print("State:   locked")
        print(f"Sync:    {vault.meta('sync_folder') or 'not set up'}")


def cmd_add(args: argparse.Namespace) -> None:
    content = sys.stdin.read() if args.content == "-" else args.content
    with _open() as vault:
        memory, created = vault.add(content, space=args.space, tags=args.tag, pinned=args.pin)
    print(f"{'Saved' if created else 'Already stored as'} {memory.id}")


def cmd_list(args: argparse.Namespace) -> None:
    with _open() as vault:
        _show(vault.memories(space=args.space, tag=args.tag)[: args.limit])


def cmd_search(args: argparse.Namespace) -> None:
    with _open() as vault:
        _show(vault.search(" ".join(args.query), space=args.space, tag=args.tag, limit=args.limit))


def cmd_edit(args: argparse.Namespace) -> None:
    with _open() as vault:
        vault.update(args.id, content=args.content, tags=args.tag, pinned=args.pin)
    print("Updated.")


def cmd_forget(args: argparse.Namespace) -> None:
    with _open() as vault:
        for memory_id in args.id:
            vault.forget(memory_id)
            print(f"Forgot {memory_id}")


def cmd_export(args: argparse.Namespace) -> None:
    with _open() as vault:
        memories = [
            {"content": m.content, "space": m.space, "tags": m.tags, "pinned": m.pinned}
            for m in vault.memories()
        ]
    text = json.dumps({"memlocker_export": 1, "memories": memories}, indent=2, ensure_ascii=False)
    if args.file == "-":
        print(text)
        return
    try:
        descriptor = os.open(args.file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise MemlockerError(f"{args.file} already exists.") from None
    with open(descriptor, "w", encoding="utf-8") as file:
        file.write(text)
    print(f"Exported {len(memories)} memories. {args.file} is NOT encrypted.", file=sys.stderr)


def cmd_import(args: argparse.Namespace) -> None:
    try:
        items = json.loads(Path(args.file).read_text(encoding="utf-8"))["memories"]
        rows = [
            (
                str(item["content"]),
                str(item.get("space", DEFAULT_SPACE)),
                [str(tag) for tag in item.get("tags", [])],
                bool(item.get("pinned", False)),
            )
            for item in items
        ]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise MemlockerError(f"{args.file} is not a memlocker export.") from exc
    with _open() as vault:
        created = [vault.add(c, space=s, tags=t, pinned=p)[1] for c, s, t, p in rows]
    print(f"Imported {sum(created)} memories; {len(created) - sum(created)} were already there.")


def cmd_backup(args: argparse.Namespace) -> None:
    with _open(unlock=False) as vault:
        vault.backup(Path(args.file))
    print(f"Wrote {args.file}. It is encrypted. `memlocker restore` brings it back.")


def cmd_restore(args: argparse.Namespace) -> None:
    # Restoring is a backup in the other direction, which also gives this copy a new device id.
    target = default_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with Vault(Path(args.file)) as saved:
        saved.backup(target)
    print(f"Restored {target}. Next: `memlocker unlock`.")


def cmd_passphrase(_: argparse.Namespace) -> None:
    with _open(unlock=False) as vault:
        vault.unlock_with_passphrase(_ask("Current passphrase"))
        vault.change_passphrase(_ask_new())
    print("Passphrase changed. Older backups still open with the old one.")


def cmd_recover(_: argparse.Namespace) -> None:
    with _open(unlock=False) as vault:
        vault.unlock_with_recovery(getpass.getpass("Recovery key: "))
        vault.change_passphrase(_ask_new())
        _remember(vault)
    print("Passphrase changed.")


def cmd_sync(args: argparse.Namespace) -> None:
    with _open() as vault:
        folder = str(Path(args.folder).resolve()) if args.folder else vault.meta("sync_folder")
        if not folder:
            raise MemlockerError("Name a folder the first time: `memlocker sync ~/Sync/memlocker`")
        report = sync(vault, FolderTransport(Path(folder)))
        vault.set_meta("sync_folder", folder)
    print(f"Sent {report.sent}, received {report.received}.")
    if report.rejected:
        print(
            f"Ignored {report.rejected} damaged or foreign files. If they were still being "
            "copied, sync again later.",
            file=sys.stderr,
        )


def cmd_join(args: argparse.Namespace) -> None:
    if default_path().exists():
        raise MemlockerError(f"A vault already exists at {default_path()}.")
    folder = Path(args.folder).resolve()
    transport = FolderTransport(folder)
    header = read_remote_header(transport)
    with Vault.join(header, _ask("Passphrase of that vault")) as vault:
        report = sync(vault, transport)
        vault.set_meta("sync_folder", str(folder))
        print(f"Joined. Received {report.received} records.")
        _remember(vault)


def cmd_config(_: argparse.Namespace) -> None:
    entry = apps.server_entry()
    print("Most apps (Claude Desktop, Cursor, ...) take this in their MCP settings file:\n")
    print(json.dumps({"mcpServers": {"memlocker": entry}}, indent=2))
    print("\nClaude Code:\n")
    print(f"  claude mcp add-json --scope user memlocker '{json.dumps(entry)}'")
    print('\nTo limit an app, add "--space", "work" or "--read-only" to its args.')


def cmd_serve(args: argparse.Namespace) -> None:
    from .server import build_server  # imported here to keep the other commands fast

    build_server(only_space=args.space, read_only=args.read_only).run()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="memlocker", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(required=True, metavar="command")

    def command(name: str, run: object, text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(run=run)
        return sub

    def filters(sub: argparse.ArgumentParser, limit: int) -> None:
        sub.add_argument("--space")
        sub.add_argument("--tag")
        sub.add_argument("--limit", type=int, default=limit)

    sub = command("setup", cmd_setup, "Set up everything: start here")
    sub.add_argument("--sync", metavar="FOLDER", help="also sync through this shared folder")
    sub.add_argument("--yes", action="store_true", help="ask nothing, and accept the defaults")
    command("disconnect", cmd_disconnect, "Remove memlocker from your AI apps")
    command("init", cmd_init, "Create your vault, and nothing else")
    command("config", cmd_config, "Show how to connect an AI app by hand")
    command("unlock", cmd_unlock, "Let AI apps on this device use the vault")
    command("lock", cmd_lock, "Stop all access until the next unlock")
    command("status", cmd_status, "Show the state of the vault")

    sub = command("add", cmd_add, "Save a memory")
    sub.add_argument("content", help="the text, or - to read it from standard input")
    sub.add_argument("--space", default=DEFAULT_SPACE)
    sub.add_argument("--tag", action="append", default=[])
    sub.add_argument("--pin", action="store_true", help="load it in every conversation")

    filters(command("list", cmd_list, "List memories, newest first"), 50)
    sub = command("search", cmd_search, "Find memories by keyword")
    sub.add_argument("query", nargs="+")
    filters(sub, 8)

    sub = command("edit", cmd_edit, "Change a memory")
    sub.add_argument("id")
    sub.add_argument("--content")
    sub.add_argument("--tag", action="append", help="replaces all tags; repeat for several")
    sub.add_argument("--pin", action=argparse.BooleanOptionalAction)
    command("forget", cmd_forget, "Delete memories").add_argument("id", nargs="+")

    sub = command("export", cmd_export, "Write all memories to a readable JSON file")
    sub.add_argument("file", help="a new file, or - for standard output")
    command("import", cmd_import, "Read memories from an export").add_argument("file")
    command("backup", cmd_backup, "Write an encrypted copy of the vault").add_argument("file")
    command("restore", cmd_restore, "Bring back a backup").add_argument("file")
    command("passphrase", cmd_passphrase, "Change your passphrase")
    command("recover", cmd_recover, "Set a new passphrase with the recovery key")

    sub = command("sync", cmd_sync, "Sync through a folder that your devices share")
    sub.add_argument("folder", nargs="?", help="remembered after the first time")
    command("join", cmd_join, "Set up this device from a sync folder").add_argument("folder")

    sub = command("serve", cmd_serve, "Run the MCP server (AI apps start this themselves)")
    sub.add_argument("--space", help="limit this app to one space")
    sub.add_argument("--read-only", action="store_true", help="do not let this app write")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        args.run(args)
    except (MemlockerError, OSError, sqlite3.Error) as exc:
        print(f"memlocker: {exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        return 130
    return 0
