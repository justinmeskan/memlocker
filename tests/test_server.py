import os
import sys

import pytest
from conftest import PASSPHRASE
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from memlocker import keys
from memlocker.server import build_server
from memlocker.vault import Vault

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def call(client, tool, **arguments):
    result = await client.call_tool(tool, arguments)
    text = result.content[0].text if result.content else ""
    assert not result.is_error, text
    return result.structured_content


async def fails(client, tool, **arguments):
    result = await client.call_tool(tool, arguments)
    assert result.is_error
    return result.content[0].text


@pytest.fixture
def ready(vault):
    keys.remember(vault)
    return vault


async def test_life_of_a_memory(ready):
    async with Client(build_server(ready.path)) as client:
        saved = await call(client, "memory_save", content="Uses a Flipper Zero", tags=["hw"])
        assert saved["created"]
        memory_id = saved["memory"]["id"]
        assert not (await call(client, "memory_save", content="Uses a Flipper Zero"))["created"]
        found = await call(client, "memory_search", query="flipper")
        assert found["result"][0]["id"] == memory_id
        await call(client, "memory_update", id=memory_id, content="Uses a HackRF One")
        listed = await call(client, "memory_list", tag="hw")
        assert listed["memories"][0]["content"] == "Uses a HackRF One"
        await call(client, "memory_forget", id=memory_id)
        assert (await call(client, "memory_list"))["total"] == 0
        assert "No memory" in await fails(client, "memory_forget", id=memory_id)


async def test_context_puts_pinned_first_and_respects_budget(ready):
    ready.add("pinned fact", pinned=True)
    for n in range(5):
        ready.add(f"{n}" * 200)
    async with Client(build_server(ready.path)) as client:
        context = await call(client, "memory_context", max_chars=500)
    assert context["memories"][0]["content"] == "pinned fact"
    assert (len(context["memories"]), context["total"]) == (3, 6)


async def test_lock_and_unlock_while_running(ready):
    ready.add("hello")
    async with Client(build_server(ready.path)) as client:
        await call(client, "memory_list")
        keys.forget(ready)
        ready.lock()
        assert "memlocker unlock" in await fails(client, "memory_list")
        ready.unlock_with_passphrase(PASSPHRASE)
        keys.remember(ready)
        assert (await call(client, "memory_list"))["total"] == 1


async def test_space_limit_is_enforced(ready):
    secret, _ = ready.add("home secret", space="home")
    async with Client(build_server(ready.path, only_space="work")) as client:
        for tool in ("memory_list", "memory_context"):
            assert (await call(client, tool))["total"] == 0
            assert "only use" in await fails(client, tool, space="home")
        assert (await call(client, "memory_search", query="secret"))["result"] == []
        assert "No memory" in await fails(client, "memory_update", id=secret.id, content="x")
        assert "No memory" in await fails(client, "memory_forget", id=secret.id)
        assert "only use" in await fails(client, "memory_save", content="x", space="home")
        assert (await call(client, "memory_save", content="x"))["memory"]["space"] == "work"


async def test_read_only_has_no_write_tools(ready):
    async with Client(build_server(ready.path, read_only=True)) as client:
        tools = (await client.list_tools()).tools
        assert {t.name for t in tools} == {"memory_context", "memory_search", "memory_list"}
        assert all(t.annotations.read_only_hint for t in tools)


async def test_missing_vault_says_what_to_do(tmp_path):
    async with Client(build_server(tmp_path / "none.db")) as client:
        assert "memlocker init" in await fails(client, "memory_list")


async def test_real_process_over_stdio():
    vault, _ = Vault.create(PASSPHRASE)
    vault.add("seen through stdio")
    vault.close()
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "memlocker", "serve"],
        env={**os.environ, "MEMLOCKER_PASSPHRASE": PASSPHRASE},
    )
    async with Client(stdio_client(parameters)) as client:
        assert (await call(client, "memory_search", query="stdio"))["result"]
