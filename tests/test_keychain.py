"""The full path through the real system keychain, in separate processes as in real life.

Opt-in, because it writes to (and cleans up) the keychain of whoever runs it.
"""

import os
import subprocess
import sys

import pytest
from conftest import PASSPHRASE
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not os.environ.get("MEMLOCKER_TEST_KEYCHAIN"), reason="opt-in"),
]


@pytest.fixture
def anyio_backend():
    return "asyncio"


def memlocker(*args, **env):
    return subprocess.run(
        [sys.executable, "-m", "memlocker", *args],
        env={**os.environ, **env},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )


async def test_unlock_serve_lock():
    created = memlocker("init", MEMLOCKER_PASSPHRASE=PASSPHRASE)
    try:
        assert "Unlocked" in created.stdout, created.stderr
        # From here on nobody supplies the passphrase: only the keychain can open the vault.
        assert "unlocked" in memlocker("status").stdout
        assert memlocker("add", "kept by the keychain").returncode == 0
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "memlocker", "serve"], env=dict(os.environ)
        )
        async with Client(stdio_client(server)) as client:
            found = await client.call_tool("memory_search", {"query": "keychain"})
            assert not found.is_error and found.structured_content["result"]
            assert memlocker("lock").returncode == 0
            refused = await client.call_tool("memory_search", {"query": "keychain"})
            assert refused.is_error and "memlocker unlock" in refused.content[0].text
        assert "State:   locked" in memlocker("status").stdout
    finally:
        memlocker("lock")
