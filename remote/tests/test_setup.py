"""`memlocker-remote setup`, with a stand-in for Tailscale and the real server."""

import json
import plistlib
import re
import socket
import subprocess
import sys

import httpx2 as httpx
import pytest
from memlocker import keys
from memlocker.errors import MemlockerError

from memlocker_remote import cli, service, tailscale
from memlocker_remote.store import Store

NAME = "my-mac.tail1234.ts.net"
FAKE = """#!{python}
import json, pathlib, sys
state = pathlib.Path({state!r})
data = json.loads(state.read_text())
args = sys.argv[1:]
data["calls"].append(args)
if args[0] == "status":
    print(json.dumps({{"BackendState": data["backend"], "Self": {{"DNSName": "{name}."}}}}))
elif args == ["up"]:
    print("To authenticate, visit:\\n\\n\\thttps://login.tailscale.com/a/abc123\\n")
    data["backend"] = "Running"
elif args[:2] == ["serve", "status"]:
    print(json.dumps(data["serve"]))
elif args[:2] == ["funnel", "--bg"]:
    web = {{"{name}:443": {{"Handlers": {{"/": {{"Proxy": args[2]}}}}}}}}
    data["serve"] = {{"TCP": {{"443": {{"HTTPS": True}}}}, "Web": web}}
elif args == ["funnel", "--https=443", "off"]:
    data["serve"] = {{}}
else:
    sys.exit(2)
state.write_text(json.dumps(data))
"""


class Machine:
    def __init__(self, state):
        self.state, self.server, self.pages = state, None, []

    def read(self):
        return json.loads(self.state.read_text())

    def write(self, **changes):
        self.state.write_text(json.dumps({**self.read(), **changes}))

    def start(self, arguments, *, keep_awake):
        self.server = subprocess.Popen(
            [sys.executable, "-m", "memlocker_remote", "serve", *arguments]
        )

    def stop(self):
        if self.server:
            self.server.kill()
            self.server.wait()
            self.server = None


@pytest.fixture
def port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return str(probe.getsockname()[1])


@pytest.fixture
def machine(monkeypatch, tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"backend": "NeedsLogin", "serve": {}, "calls": []}))
    program = tmp_path / "tailscale"
    program.write_text(FAKE.format(python=sys.executable, state=str(state), name=NAME))
    program.chmod(0o755)
    made = Machine(state)
    monkeypatch.setattr(tailscale, "find", lambda: [str(program)])
    monkeypatch.setattr(tailscale, "_as_admin", lambda command: command)
    monkeypatch.setattr(tailscale.webbrowser, "open", made.pages.append)
    monkeypatch.setattr(service, "start", made.start)
    monkeypatch.setattr(service, "stop", made.stop)
    real = cli._answers
    monkeypatch.setattr(
        cli, "_answers", lambda base, url, seconds: base == url or real(base, url, seconds=seconds)
    )
    yield made
    made.stop()


def test_setup_from_nothing_then_again_then_stop(machine, vault, port, capfd):
    assert cli.main(["setup", "--yes", "--port", port]) == 0
    out = capfd.readouterr().out
    assert f"https://{NAME}/mcp" in out
    assert re.search(r"[2-9A-Z]{5}-[2-9A-Z]{5}", out)
    assert machine.pages == ["https://login.tailscale.com/a/abc123"]
    funnel = ["funnel", "--bg", f"http://127.0.0.1:{port}"]
    assert funnel in machine.read()["calls"]
    reply = httpx.post(f"http://127.0.0.1:{port}/mcp", headers={"Host": NAME}, trust_env=False)
    assert reply.status_code == 401

    assert cli.main(["setup", "--yes", "--port", port]) == 0
    assert cli.main(["code"]) == 0
    assert cli.main(["stop"]) == 0
    assert machine.server is None and machine.read()["serve"] == {}


def test_saying_nothing_changes_nothing(machine, vault, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert cli.main(["setup"]) == 0
    assert machine.read()["calls"] == [] and machine.server is None


def test_never_takes_over_an_address_in_use(machine, vault, port, capfd):
    web = {f"{NAME}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}
    machine.write(serve={"Web": web})
    assert cli.main(["setup", "--yes", "--port", port]) == 1
    assert "127.0.0.1:3000" in capfd.readouterr().err
    assert cli.main(["stop"]) == 0
    assert machine.read()["serve"] == {"Web": web}


def test_port_in_use_leaves_nothing_open(machine, vault, port, capfd):
    assert cli.main(["setup", "--yes", "--port", port]) == 0
    machine.stop()
    with socket.socket() as other:
        other.bind(("127.0.0.1", int(port)))
        other.listen()
        assert cli.main(["setup", "--yes", "--port", port]) == 1
    assert "--port" in capfd.readouterr().err
    assert machine.read()["serve"] == {}


def test_needs_an_unlocked_vault(machine, vault, port, monkeypatch, capfd):
    keys.forget(vault)
    assert cli.main(["setup", "--yes", "--port", port]) == 1
    assert "unlock" in capfd.readouterr().err
    monkeypatch.setenv("MEMLOCKER_PASSPHRASE", "correct horse battery staple")
    assert cli.main(["setup", "--yes", "--port", port]) == 1
    assert machine.read()["calls"] == []


def test_mac_download_must_be_signed_by_tailscale(monkeypatch):
    commands = []

    def run(command, **_):
        commands.append(command[0])
        signer = "Developer ID Installer: Somebody Else (ABCDE12345)"
        return subprocess.CompletedProcess(command, 0, stdout=signer, stderr="")

    monkeypatch.setattr(tailscale, "_download", lambda url, target: target.write_bytes(b"x"))
    monkeypatch.setattr(tailscale.subprocess, "run", run)
    with pytest.raises(MemlockerError, match="not signed"):
        tailscale._install_mac()
    assert commands == ["/usr/sbin/pkgutil"]  # and it was never opened


def test_service_files(monkeypatch, tmp_path):
    done = []
    monkeypatch.setattr(service, "_do", lambda *command: done.append(command) or True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    Store().close()  # makes the folder for the log

    monkeypatch.setattr(sys, "platform", "darwin")
    service.start(["--port", "8765"], keep_awake=True)
    settings = plistlib.loads(service._plist().read_bytes())
    assert settings["ProgramArguments"][:2] == ["/usr/bin/caffeinate", "-s"]
    assert settings["ProgramArguments"][-2:] == ["--port", "8765"]
    assert "bootstrap" in done[-1]
    service.stop()
    assert not service._plist().exists()

    monkeypatch.setattr(sys, "platform", "linux")
    service.start(["--space", 'a "b" 100%'], keep_awake=False)
    assert '"a \\"b\\" 100%%"' in service._unit().read_text()
    service.stop()
    assert not service._unit().exists()
