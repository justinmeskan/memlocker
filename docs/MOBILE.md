# Plan: phones, and how the project can earn money

Built so far: the free [Android app](../android/README.md), which syncs through a folder, and the
[remote/](../remote/README.md) package, which gives AI apps on a phone direct access through
Tailscale Funnel and an OAuth sign-in (not yet reviewed by an outsider). The relay and the hosted
tunnel below do not exist yet.

## The rule

Charge for **running a service**, never for a feature of the app. Hosting costs money every month,
so a monthly price is honest. Anything that runs only on the user's device stays free.

## The problem with phones

AI apps on phones cannot start a local program. They talk to *remote* MCP servers over HTTPS, and
the request usually comes from the AI provider's cloud. The obvious product, "we host your memory
server", would need the decrypted memories on our machine. That breaks the main promise, so we do
not build it. Two designs keep it.

### 1. Relay (first)

The phone app already holds its own copy of the vault. A small relay would pass encrypted records
between devices, for people who do not want to run Syncthing.

- The relay implements `Transport`: list, read, write and delete opaque blobs. It has no keys.
- `vault.json` holds the data key wrapped by the passphrase. On a relay that would let an operator
  try to guess weak passphrases, so the hosted version must **not** upload it. Pair a phone by
  scanning a QR code from the computer instead.
- The relay does learn an account, IP addresses, record counts, sizes and times. Say so.
- The app has no internet permission today, and that is worth keeping. Ship the relay connection as
  a separate add-on app, so that nobody has to give the guarantee up.

### 2. Private tunnel (second)

This lets the AI app on a phone use memory directly. The user's own computer serves MCP over HTTPS,
and the relay forwards the connection **without terminating TLS** (routing on the host name only).
Certificates and keys stay on the user's computer.

- It needs OAuth on that endpoint, because it is reachable from the internet. This is the riskiest
  piece of the plan, and it should have an outside security review before release.
- It works only while that computer is on.

## What is free and what is paid

| Free, in this repository             | Paid, optional                         |
| ------------------------------------ | -------------------------------------- |
| The whole app, without limits        | Hosted relay: sync with nothing to set up |
| Folder sync on any number of devices | Hosted tunnel for AI apps on phones    |
| The Android app                      |                                        |
| The `Transport` interface            | Support                                |
| Relay server code, to host yourself  |                                        |

Publishing the relay code costs some sales, but it is what makes "no bait and switch" checkable.

## Order of work

1. Release the desktop app and learn whether people use it.
2. Put the Android app in a store (this needs a permanent signing key), and add fingerprint unlock.
3. Build the relay, with an `HttpTransport` in a separate, optional package. The core keeps its
   test that forbids network code.
4. Build the tunnel, after a security review.
