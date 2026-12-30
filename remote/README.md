# memlocker-remote

Optional. Lets an AI app that can only reach *remote* MCP servers, such as Claude on a phone, use
the memlocker on your own computer. You sign in with GitHub, Google, Facebook or X.

> **Status: experimental, and not reviewed by an outside security expert.** This puts a door to
> your memories on the internet. Try it with a test vault first (`MEMLOCKER_HOME=/tmp/test`).

## Set up

You need a tunnel that gives a **fixed** https address to a port on your computer, for example a
named Cloudflare Tunnel or Tailscale Funnel. From a copy of this repository:

```bash
uv tool install ./remote --with-editable .

memlocker-remote url https://mem.example.com   # your tunnel's address
memlocker-remote add github                    # tells you what to create, and where
memlocker-remote serve                         # leave this running; tunnel to port 8765

# in a second terminal:
memlocker-remote link github                   # prints a link that works once: open it
```

Then add `https://mem.example.com/mcp` as a custom connector in your AI app and sign in.

| Provider | Create the OAuth app at                        | Good to know                            |
| -------- | ---------------------------------------------- | --------------------------------------- |
| GitHub   | <https://github.com/settings/developers>       | The easiest. Start here                 |
| Google   | <https://console.cloud.google.com/auth/clients> | While "in testing", add yourself as a test user |
| Facebook | <https://developers.facebook.com/apps>         | While in development, only the app's own people can sign in, which is what you want |
| X        | <https://console.x.com>                        | X charges for API use                   |

Everyone who runs memlocker creates their own OAuth app, because a provider only sends people back
to addresses that were registered with it.

## Who gets in

- **Only accounts you linked.** The first stranger to find the address does not become the owner.
  Accounts are recognised by the provider's permanent id, never by e-mail address or user name.
- **Only apps at claude.ai and claude.com**, or on your own computer. `serve --allow-app HOST` adds
  another one.
- **Only after a click** on a page that names the app and where the access goes.

`memlocker-remote accounts`, `unlink` and `signout` take effect at once, and so does
`memlocker lock`. `serve --space work --read-only` limits what remote apps can reach.

## What is stored

Client secrets go in your system keychain (or `MEMLOCKER_GITHUB_CLIENT_ID` and `_CLIENT_SECRET` in
the environment). `remote.db`, next to your vault, holds linked accounts, registered apps, and
hashes of codes and tokens. It holds no memories, and the providers' tokens are never stored.

## What this does not protect against

- **Your tunnel.** If the tunnel company ends HTTPS on its own servers, as Cloudflare does, it can
  technically read what passes through. Tailscale Funnel ends HTTPS on your computer.
- **Whoever takes over your GitHub, Google, ... account.** Turn on two-factor sign-in there.
- **The AI app.** What it looks up goes to its provider, as always.

## Development

```bash
cd remote && uv sync && uv run pytest
```
