"""Uses the real app on an emulator, as a person would, together with the real Python program.

    uv run python android/e2e.py app-release.apk screenshots/

It installs over, and then removes, any memlocker on the connected device: emulators only.
"""

import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

PASSPHRASE = "correct horse battery staple"
APP = "app.memlocker"
PHONE_FOLDER = "/sdcard/memlocker"


def adb(*args):
    return subprocess.run(["adb", *args], check=True, capture_output=True, timeout=60).stdout


def shell(command):
    return adb("shell", command).decode()


def nodes():
    raw = adb("exec-out", "uiautomator", "dump", "/dev/tty").decode(errors="replace")
    match = re.search(r"<\?xml.*</hierarchy>", raw, re.DOTALL)
    return list(ET.fromstring(match[0]).iter("node")) if match else []


def find(text, timeout=30):
    """Wait for something on screen whose text or description contains this."""
    end = time.monotonic() + timeout
    seen = []
    while time.monotonic() < end:
        try:
            seen = nodes()
        except (subprocess.SubprocessError, ET.ParseError):
            continue
        if any("isn't responding" in (n.get("text") or "") for n in seen):
            # The emulator's own launcher, on a slow machine. Our app never shows this unnoticed:
            # it would fail to respond to the next step.
            shell("input keyevent TAB TAB ENTER")
            shell(f"am start -W -n {APP}/.MainActivity")
            continue
        values = [(n.get("text") or n.get("content-desc") or "", n) for n in seen]
        # An exact match wins, so that "memlocker" does not hit a longer sentence.
        for exact in (True, False):
            for value, node in values:
                a, b = value.casefold(), text.casefold()
                if a == b or (not exact and b in a):
                    return node
        time.sleep(0.5)
    shown = [n.get("text") for n in seen if n.get("text")]
    raise AssertionError(f"{text!r} did not appear. On screen: {shown}")


def absent(text):
    assert not any(text in (n.get("text") or "") for n in nodes()), f"{text!r} is on screen"


def tap(text):
    left, top, right, bottom = map(int, re.findall(r"\d+", find(text).get("bounds")))
    shell(f"input tap {(left + right) // 2} {(top + bottom) // 2}")
    time.sleep(1)


def write(text):
    shell(f"input text '{text.replace(' ', '%s')}'")
    time.sleep(0.5)


def back():
    shell("input keyevent BACK")
    time.sleep(1)


def main(apk, pictures):
    pictures.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp())
    env = {**os.environ, "MEMLOCKER_HOME": str(work / "home"), "MEMLOCKER_PASSPHRASE": PASSPHRASE}

    def computer(*args):
        command = [sys.executable, "-m", "memlocker", *args]
        return subprocess.run(command, env=env, check=True, capture_output=True, text=True).stdout

    def picture(name):
        (pictures / f"{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))

    try:
        shell("settings put global hide_error_dialogs 1")
        shared = work / "memlocker"
        shared.mkdir()
        computer("init")
        computer("add", "I solder with a Pinecil", "--space", "home", "--tag", "electronics")
        computer("add", "Prefers short answers", "--pin")
        computer("sync", str(shared))
        shell(f"rm -rf {PHONE_FOLDER}")
        adb("push", str(shared), PHONE_FOLDER)

        adb("install", "-r", str(apk))
        shell(f"am start -W -n {APP}/.MainActivity")
        find("Bring your memories")
        picture("1-welcome")
        tap("Choose folder")
        tap("memlocker")
        tap("Use this folder")
        tap("Allow")
        find("Folder chosen")

        tap("Passphrase")
        write("wrong horse battery staple")
        back()  # closes the keyboard
        tap("Unlock")
        find("Wrong passphrase")
        tap("OK")
        print("ok: a wrong passphrase is refused")

        shell("input keyevent KEYCODE_MOVE_END")
        shell("input keyevent " + " ".join(["DEL"] * 30))
        tap("Passphrase")
        write(PASSPHRASE)
        back()
        tap("Unlock")
        find("I solder with a Pinecil")
        find("Prefers short answers")
        picture("2-memories")
        print("ok: memories from the computer are on the phone")

        shell(
            "am start -W -a android.intent.action.SEND -t text/plain "
            f"--es android.intent.extra.TEXT 'Shared from another app' {APP}"
        )
        find("Shared from another app")
        picture("3-editor")
        tap("Save")
        find("Search")
        find("Shared from another app")

        tap("I solder with a Pinecil")
        tap("Forget")
        find("on all of your devices")
        tap("Forget")
        find("Search")
        absent("Pinecil")
        time.sleep(3)

        pulled = work / "pulled"
        adb("pull", PHONE_FOLDER, str(pulled))
        print(computer("sync", str(pulled)))
        listed = computer("list")
        print(listed)
        assert "Shared from another app" in listed and "Pinecil" not in listed
        print("ok: changes from the phone are on the computer")

        tap("Share with an AI app")
        find("as readable text")
        picture("4-share")
        tap("Cancel")

        tap("Lock")
        find("Unlock your memories")
        absent("Shared from another app")
        shell(f"am force-stop {APP}")
        shell(f"am start -W -n {APP}/.MainActivity")
        find("Unlock your memories")
        print("ok: it is locked, and stays locked after a restart")
        print("All good.")
    except BaseException:
        picture("failure")
        print(adb("logcat", "-d", "-t", "150", "*:E").decode(errors="replace"))
        raise
    finally:
        subprocess.run(["adb", "uninstall", APP], capture_output=True)


main(Path(sys.argv[1]), Path(sys.argv[2]))
