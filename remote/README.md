# memlocker-remote

Optional. Lets Claude on your phone use the memlocker on your own computer.

> **Status: experimental, and not reviewed by an outside security expert.** This puts a door to
> your memories on the internet. Try it with a test vault first (`MEMLOCKER_HOME=/tmp/test`).

## Set up: one command

```bash
curl -LsSf https://raw.githubusercontent.com/justinmeskan/memlocker/main/install.sh | sh -s -- --phone
```

It installs memlocker and [Tailscale](https://tailscale.com), starts a small server in the
background, and shows you **an address and a one-time code**. What is left for you:

1. Sign in to Tailscale (free), and click the button that allows Funnel.
2. In Claude: Customize > Connectors, add a custom connector, and paste the address.
3. Type the code on the page that opens.

Your computer must be on. On a Mac, setup can keep it awake while it is plugged in.

| You want to...            | Command                              |
| ------------------------- | ------------------------------------ |
| connect another app       | `memlocker-remote code`              |
| see who has access        | `memlocker-remote accounts`          |
| sign every app out        | `memlocker-remote signout`           |
| limit what it can reach   | `memlocker-remote setup --space work --read-only` |
| switch it all off         | `memlocker-remote stop`              |

## Advanced: sign in with GitHub, Google, Facebook or X

You can use an account instead of a code. You can also bring your own tunnel instead of Tailscale:
give its address with `memlocker-remote url https://...` and run `memlocker-remote serve`.

```bash
memlocker-remote add github      # tells you what to create, and where
memlocker-remote setup           # restarts the server, so that it knows
memlocker-remote link github     # prints a link that works once: open it
```

| Provider | Create the OAuth app at                        | Good to know                            |
| -------- | ---------------------------------------------- | --------------------------------------- |
| GitHub   | <https://github.com/settings/developers>       | The easiest. Start here                 |
| Google   | <https://console.cloud.google.com/auth/clients> | While "in testing", add yourself as a test user |
| Facebook | <https://developers.facebook.com/apps>         | While in development, only the app's own people can sign in, which is what you want |
| X        | <https://console.x.com>                        | X charges for API use                   |

Everyone who runs memlocker creates their own OAuth app, because a provider only sends people back
to addresses that were registered with it.

## Who gets in

- **Only you**, with a one-time code from your computer or an account you linked. The first stranger to find the address does not become the owner.
  Codes last an hour, work once, and are far too long to guess. Accounts are recognised by the provider's permanent id, never by e-mail address or user name.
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

- **Your tunnel.** Tailscale Funnel ends HTTPS on your computer, so Tailscale passes along
  encrypted data. A tunnel that ends HTTPS on its own servers, as Cloudflare does, can technically
  read it.
- **Your Tailscale account.** Whoever takes it over controls where your address leads.
- **Whoever takes over your GitHub, Google, ... account.** Turn on two-factor sign-in there.
- **The AI app.** What it looks up goes to its provider, as always.

## Development

```bash
cd remote && uv sync && uv run pytest
```
