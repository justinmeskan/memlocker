"""The promises in the README, as tests: if one is broken, the build fails."""

import ast
from pathlib import Path

import memlocker

SOURCES = sorted(Path(memlocker.__file__).parent.rglob("*.py"))
NETWORK = {
    "aiohttp",
    "asyncio",
    "ftplib",
    "http",
    "httpx",
    "httpx2",
    "requests",
    "smtplib",
    "socket",
    "socketserver",
    "ssl",
    "telnetlib",
    "urllib",
    "urllib3",
    "websockets",
    "xmlrpc",
}


def imports(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            yield node.module.split(".")[0]


def test_our_code_never_uses_the_network():
    assert SOURCES
    for path in SOURCES:
        assert not NETWORK & set(imports(path)), path


def test_server_only_speaks_stdio():
    source = (Path(memlocker.__file__).parent / "server.py").read_text()
    cli = (Path(memlocker.__file__).parent / "cli.py").read_text()
    assert "streamable" not in source + cli and ".run()" in cli
