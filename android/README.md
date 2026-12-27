# memlocker for Android

Your encrypted memories on your phone (Android 11 or newer), free like the rest of the project.

- Search, add, edit and forget memories, offline.
- **Save from any app:** select text, or tap *Share*, and choose memlocker.
- **Use with any AI app:** *Share with an AI app* hands the memories on screen, pinned ones first,
  to ChatGPT, Claude, Gemini or whatever you pick. Search first to share only what matters.
- **No permissions at all, not even internet.** Android itself then guarantees that the app cannot
  send your data anywhere. Check it under *App info*, *Permissions*.

AI apps on phones cannot start a local MCP server, so they cannot look things up by themselves as
they do on a computer. You choose what to share. [The plan](../docs/MOBILE.md) covers what comes
next.

## Set it up

1. On your computer: `memlocker setup --sync ~/Sync/memlocker`
2. Get that folder onto the phone. [Syncthing](https://syncthing.net) keeps it up to date over your
   own network; copying it over USB works too. Android does not hand out the top of the storage or
   the Download folder itself, so use a folder of its own.
3. Install the app (signed in to GitHub, open the newest green run under
   [Actions, Android](https://github.com/justinmeskan/memlocker/actions/workflows/android.yml) and
   download `memlocker-android`), choose the folder and enter your passphrase.

The app syncs with the folder when you unlock it and after every change. On the computer, run
`memlocker sync` to pick up what the phone wrote.

## Good to know

- It locks itself five minutes after you leave it, and whenever Android closes it.
- Your vault is created on a computer first; the app joins it. The recovery key also works there.
- Unlocking needs 64 MB of free memory, by design: that is what makes guessing expensive.

## Build it

Open this folder in Android Studio, or:

```bash
./gradlew :app:assembleRelease     # app/build/outputs/apk/release/app-release.apk
./gradlew :core:test               # the vault engine, no Android needed
./interop.sh                       # Python and Kotlin read each other's records
```

That APK is signed with your own machine's debug key. Android refuses to update an app with one
signed by another machine: sync, uninstall, and install the new one.

| Part                | Purpose                                                            |
| ------------------- | ------------------------------------------------------------------ |
| `core/`             | The vault in plain Kotlin: the same format as `crypto.py` and co.  |
| `app/`              | The screens, the sync folder and the lock. No outside UI libraries |
| `e2e.py`            | Uses the app on an emulator as a person would                      |

The only outside library is Bouncy Castle, for Argon2id.
