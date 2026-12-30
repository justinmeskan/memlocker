# memlocker

One memory for all of your AI apps, encrypted on your own device.

memlocker is an [MCP](https://modelcontextprotocol.io) server. Tell one assistant that you prefer
tabs, and every connected assistant knows. Your memories live in a single encrypted file that you
own, not in a provider's account.

- **Works with any MCP client that can start a local server**, such as Claude Desktop, Claude
  Code and Cursor.
- **Encrypted at rest** with AES-256-GCM. Your passphrase goes through Argon2id.
- **No account, no telemetry, no network code.** A test fails the build if any is added.
  (Phone access is a [separate, optional package](remote/README.md).)
- **Yours to take.** Export to plain JSON whenever you like.

> **Status: 0.1, new and not independently audited.** Keep backups.

## The promise

Everything in this repository is free under the Apache-2.0 licence, and stays complete:

1. Saving, searching, spaces, export, backup, recovery and device-to-device sync are never moved
   behind a payment, limited in number, or slowed down.
2. There are no licence checks, "upgrade" prompts or disabled buttons in this app.
3. A paid service may sell *hosting and convenience* for phones ([the plan](docs/MOBILE.md)). It
   uses the same open interface anyone can implement, and folder sync remains a free alternative.
4. If you stop paying for such a service, your vault keeps working. It was always on your device.

The licence cannot be withdrawn from versions already published, so anyone may fork the project
if this promise is broken.

## Install: one command

For macOS and Linux. Open the Terminal app, paste this line and press Enter:

```bash
curl -LsSf https://raw.githubusercontent.com/justinmeskan/memlocker/main/install.sh | sh
```

That is all. It installs what is needed, creates your vault, finds your AI apps and connects them.
Press Enter at every question if you are unsure, and **write down what it tells you to write down**.
Then restart your AI app and say: *"Remember that I like short answers."*

At the end it asks whether you want your memories **in Claude on your phone** too. Say yes, and it
sets that up as well: see [memlocker-remote](remote/README.md) for what happens and the risks.

It can connect Claude Desktop, Claude Code, Cursor, Windsurf, LM Studio, Gemini CLI and Codex. It
keeps your other settings, and saves the original file next to the changed one.

| You want to...                       | Command                                  |
| ------------------------------------ | ---------------------------------------- |
| sync with your phone or another computer | `memlocker setup --sync ~/Sync/memlocker` |
| connect an app you installed later   | `memlocker setup`                        |
| disconnect your apps                 | `memlocker disconnect`                   |
| connect some other app by hand       | `memlocker config`                       |
| update to the newest version         | run the install line again               |
| use it from Claude on your phone     | run the install line again and answer yes |
| remove the program (not your vault)  | `memlocker disconnect`, then `uv tool uninstall memlocker` |

If your terminal cannot find `memlocker`, open a new one. If macOS asks whether Python may use the
"memlocker" keychain item, for example after an update, that is this app reading its own key.

## Daily use

```bash
memlocker add "I solder with a Pinecil" --space home --tag electronics
memlocker search solder
memlocker list
memlocker edit <id> --content "I solder with a Hakko"
memlocker forget <id>

memlocker lock           # AI apps lose access at once, even running ones
memlocker unlock

memlocker backup vault-backup.db     # encrypted; `restore` brings it back
memlocker export memories.json       # readable, NOT encrypted
```

To limit one app, add arguments to its entry: `"--space", "work"` hides everything else from it,
and `"--read-only"` removes the tools that write.

## Sync your devices, free

Any folder that reaches your other computer will do: Syncthing, a USB stick, a NAS or a cloud
drive. Only ciphertext is written to it.

```bash
memlocker setup --sync ~/Sync/memlocker   # once on every computer; finds an existing vault
memlocker sync                            # whenever you like
```

If two devices edit the same memory between syncs, the one with more edits wins (ties are broken
the same way everywhere) and the other edit is dropped.

## On your phone, free

The [Android app](android/README.md) opens the same vault through the same sync folder. Save text
from any app, and share memories with any AI app. It has no internet permission.

## What is protected, and what is not

| Someone who has...                     | can read your memories?                             |
| -------------------------------------- | --------------------------------------------------- |
| your vault file, a backup, sync folder | No, unless they guess your passphrase               |
| write access to the sync folder        | No. They can delete files, but not forge or alter   |
| malware running as you, while unlocked | **Yes.** No local app can prevent that              |
| **the AI app you connect**             | **Yes, whatever it looks up**                       |

That last row matters most. When an assistant recalls a memory, the text becomes part of your
conversation and **goes to that assistant's provider**. memlocker controls where memories are
*stored*, not what happens after an app reads them. For memories that never leave your device, use
a local model, or keep them in a space that your cloud apps cannot see.

Also good to know:

- The file reveals how many records it has, their rough sizes and edit counts. Nothing else.
- While unlocked, the key sits in your system keychain (macOS Keychain, Windows Credential
  Manager, Secret Service on Linux). memlocker refuses keychains that store plain files.
- Changing the passphrase does not lock old backups; those still open with the old one.
- An AI can be tricked by text it reads into saving a false memory. Look through `memlocker list`
  now and then.
- Lose both the passphrase and the recovery key, and the memories are gone. There is no back door.

**Servers without a keychain:** set `MEMLOCKER_PASSPHRASE` in the environment of the MCP server.
That is weaker, because the passphrase then sits in a settings file, and `memlocker lock` cannot
stop a server that has it.

## Development

```bash
uv sync
uv run pytest
uv run ruff check . && uv run mypy
MEMLOCKER_TEST_KEYCHAIN=1 uv run pytest tests/test_keychain.py   # uses your real keychain
```

| File         | Purpose                                                      |
| ------------ | ------------------------------------------------------------ |
| `crypto.py`  | All cryptography. Start here to audit                        |
| `vault.py`   | The encrypted SQLite file, and every operation on it         |
| `search.py`  | Keyword ranking in memory (an index on disk would leak words)|
| `keys.py`    | The system keychain                                          |
| `sync.py`    | Encrypted sync, and the `Transport` interface                |
| `server.py`  | The MCP tools                                                |
| `apps.py`    | Finds AI apps and connects them                              |
| `cli.py`     | The commands                                                 |
| `android/`   | The Android app, with its own implementation of the format   |
| `remote/`    | Optional and separate: HTTP access behind OAuth sign-in      |
