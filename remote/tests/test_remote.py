"""The whole sign-in, with fake providers, and the ways somebody might try to get around it."""

import base64
import re
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx2 as httpx
import pytest
from memlocker import keys
from memlocker.errors import MemlockerError

from memlocker_remote import auth as auth_module
from memlocker_remote import cli
from memlocker_remote.app import build_app, check_url
from memlocker_remote.auth import Auth
from memlocker_remote.providers import PROVIDERS, Credentials, challenge, load_credentials
from memlocker_remote.store import Store, digest, store_path

pytestmark = pytest.mark.anyio
URL = "https://mem.example.com"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 64


class Providers:
    """Answers like GitHub, Google, Facebook and X. `user` is whoever is signed in there."""

    def __init__(self):
        self.user = "1001"
        self.down = False
        self.challenges = {}

    def __call__(self, request):
        if self.down:
            raise httpx.ConnectError("down", request=request)
        url = str(request.url)
        for provider in PROVIDERS.values():
            if url == provider.token_url:
                form = dict(parse_qsl(request.content.decode()))
                secret = form.get("client_secret")
                if provider.basic_auth:
                    raw = request.headers["authorization"].removeprefix("Basic ")
                    secret = base64.b64decode(raw).decode().split(":")[1]
                assert secret == f"{provider.key}-secret"
                assert form["redirect_uri"] == f"{URL}/callback/{provider.key}"
                if provider.pkce:
                    assert challenge(form["code_verifier"]) == self.challenges[provider.key]
                return httpx.Response(200, json={"access_token": "provider-token"})
            if url == provider.user_url:
                assert request.headers["authorization"] == "Bearer provider-token"
                if provider.key == "x":
                    return httpx.Response(200, json={"data": {"id": self.user, "username": "j"}})
                account = int(self.user) if provider.key == "github" else self.user
                return httpx.Response(
                    200, json={provider.id_path[0]: account, provider.name_path[0]: "<b>j</b>"}
                )
        raise AssertionError(url)


class World:
    def __init__(self, store, auth, app, providers):
        self.store, self.auth, self.app, self.providers = store, auth, app, providers
        self.browser = self.new_browser()

    def new_browser(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=URL)

    async def register(self, uri=CLAUDE, name="Claude"):
        return await self.browser.post(
            "/register",
            json={
                "redirect_uris": [uri],
                "client_name": name,
                "token_endpoint_auth_method": "none",
            },
        )

    async def start(self, client_id, browser=None, **extra):
        query = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": CLAUDE,
            "code_challenge": challenge(VERIFIER),
            "code_challenge_method": "S256",
            "state": "app-state",
            "resource": f"{URL}/mcp",
            **extra,
        }
        reply = await (browser or self.browser).get("/authorize", params=query)
        return reply.headers["location"]

    async def press(self, page_url, provider="github", browser=None):
        """Open the consent page and press a button. Returns the address at the provider."""
        browser = browser or self.browser
        page = await browser.get(page_url)
        fields = dict(re.findall(r'name=(\w+) value="([^"]*)"', page.text))
        reply = await browser.post("/signin", data={**fields, "provider": provider})
        assert reply.status_code == 303, reply.text
        query = parse_qs(urlsplit(reply.headers["location"]).query)
        self.providers.challenges[provider] = query.get("code_challenge", [""])[0]
        return query

    async def come_back(self, query, provider="github", browser=None):
        return await (browser or self.browser).get(
            f"/callback/{provider}", params={"state": query["state"][0], "code": "provider-code"}
        )

    async def link(self, provider="github"):
        self.store.put("link", digest("one-time"), {"provider": provider}, ttl=600)
        page = (await self.browser.get("/link?code=one-time")).headers["location"]
        return await self.come_back(await self.press(page, provider), provider)

    async def sign_in(self, provider="github"):
        client_id = (await self.register()).json()["client_id"]
        reply = await self.come_back(
            await self.press(await self.start(client_id), provider), provider
        )
        return client_id, dict(parse_qsl(urlsplit(reply.headers["location"]).query))

    async def token(self, client_id, **form):
        return await self.browser.post("/token", data={"client_id": client_id, **form})

    async def redeem(self, client_id, code, verifier=VERIFIER):
        return await self.token(
            client_id,
            grant_type="authorization_code",
            code=code,
            redirect_uri=CLAUDE,
            code_verifier=verifier,
        )

    async def tokens(self, provider="github"):
        client_id, answer = await self.sign_in(provider)
        return client_id, (await self.redeem(client_id, answer["code"])).json()

    async def mcp(self, token=None, **headers):
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return await self.browser.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream", **headers},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "t", "version": "1"},
                },
            },
        )


@pytest.fixture
async def world(vault):
    providers = Providers()
    store = Store()
    auth = Auth(
        store,
        URL,
        {k: Credentials(f"{k}-id", f"{k}-secret") for k in PROVIDERS},
        http=httpx.AsyncClient(transport=httpx.MockTransport(providers)),
    )
    app = build_app(auth, vault.path)
    async with app.router.lifespan_context(app):
        yield World(store, auth, app, providers)
    store.close()


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_link_sign_in_and_use(world, provider):
    linked = await world.link(provider)
    assert linked.status_code == 200 and "Linked" in linked.text and "<b>" not in linked.text
    client_id, answer = await world.sign_in(provider)
    assert answer["state"] == "app-state"
    tokens = (await world.redeem(client_id, answer["code"])).json()
    assert (await world.mcp(tokens["access_token"])).status_code == 200


async def test_nobody_gets_in_without_a_token(world):
    for token in (None, "made-up"):
        reply = await world.mcp(token)
        assert reply.status_code == 401
        assert "resource_metadata" in reply.headers["www-authenticate"]


async def test_metadata_names_this_server_exactly(world):
    server = (await world.browser.get("/.well-known/oauth-authorization-server")).json()
    resource = (await world.browser.get("/.well-known/oauth-protected-resource/mcp")).json()
    assert server["issuer"] == URL
    assert resource["authorization_servers"] == [URL] and resource["resource"] == f"{URL}/mcp"


async def test_first_stranger_does_not_become_the_owner(world):
    _, answer = await world.sign_in()
    assert answer["error"] == "access_denied" and "code" not in answer


async def test_another_account_is_refused(world):
    await world.link()
    world.providers.user = "2002"
    assert (await world.sign_in())[1]["error"] == "access_denied"
    # The same number at another provider is another person.
    world.providers.user = "1001"
    assert (await world.sign_in("google"))[1]["error"] == "access_denied"


async def test_link_works_once_and_only_for_its_provider(world):
    await world.link("github")
    assert (await world.browser.get("/link?code=one-time")).status_code == 400
    world.store.put("link", digest("two"), {"provider": "github"}, ttl=600)
    page = await world.browser.get("/link?code=two", follow_redirects=True)
    assert "GitHub" in page.text and "Google" not in page.text
    fields = dict(re.findall(r'name=(\w+) value="([^"]*)"', page.text))
    reply = await world.browser.post("/signin", data={**fields, "provider": "google"})
    assert reply.status_code == 400


async def test_unknown_apps_cannot_register(world):
    for uri in (
        "https://evil.example/cb",
        "https://claude.ai.evil.example/cb",
        "https://claude.ai@evil.example/cb",
        "https://claude.ai:8443/cb",
        "http://claude.ai/cb",
        "javascript:alert(1)//claude.ai",
        "https://claude.ai/cb#x",
    ):
        assert (await world.register(uri)).status_code == 400, uri
    assert (await world.register("http://localhost:3000/cb")).status_code == 201


async def test_stolen_link_to_the_provider_does_not_work_in_another_browser(world):
    """The attacker clicks 'continue' and sends the victim to GitHub, which waves them through."""
    await world.link()
    client_id = (await world.register()).json()["client_id"]
    attacker = world.new_browser()
    query = await world.press(await world.start(client_id, attacker), browser=attacker)
    victim = await world.come_back(query)
    assert victim.status_code == 400 and "location" not in victim.headers


async def test_consent_cannot_be_forged(world):
    client_id = (await world.register(name="<script>x</script>")).json()["client_id"]
    page_url = await world.start(client_id)
    page = await world.browser.get(page_url)
    assert "<script>" not in page.text and "claude.ai" in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    cookie = page.headers["set-cookie"].lower()
    assert all(word in cookie for word in ("httponly", "secure", "samesite=lax"))
    fields = dict(re.findall(r'name=(\w+) value="([^"]*)"', page.text)) | {"provider": "github"}
    # Without the page's secret, and without the cookie (a form on another site sends none).
    assert (await world.browser.post("/signin", data={**fields, "form": "x"})).status_code == 400
    assert (await world.new_browser().post("/signin", data=fields)).status_code == 400


async def type_code(world, client_id, code):
    page_url = await world.start(client_id)
    page = await world.browser.get(page_url)
    fields = dict(re.findall(r'name=(\w+) value="([^"]*)"', page.text))
    return await world.browser.post("/signin", data={**fields, "code": code})


async def test_one_time_code_signs_in_once(world):
    code = auth_module.new_pair_code(world.store)
    client_id = (await world.register()).json()["client_id"]
    assert (await type_code(world, client_id, "WRONG-WRONG")).status_code == 400
    assert (await type_code(world, client_id, "")).status_code == 400
    reply = await type_code(world, client_id, f" {code.lower()} ")
    answer = dict(parse_qsl(urlsplit(reply.headers["location"]).query))
    tokens = (await world.redeem(client_id, answer["code"])).json()
    assert (await world.mcp(tokens["access_token"])).status_code == 200
    assert (await type_code(world, client_id, code)).status_code == 400
    (subject,) = world.store.all("identity")
    assert cli.main(["unlink", subject]) == 0
    assert (await world.mcp(tokens["access_token"])).status_code == 401


async def test_only_the_newest_code_counts_and_it_expires(world, monkeypatch):
    client_id = (await world.register()).json()["client_id"]
    old = auth_module.new_pair_code(world.store)
    auth_module.new_pair_code(world.store)
    assert (await type_code(world, client_id, old)).status_code == 400
    monkeypatch.setattr(auth_module, "PAIR_TTL", -1)
    late = auth_module.new_pair_code(world.store)
    assert (await type_code(world, client_id, late)).status_code == 400


async def test_code_guesses_run_out(world):
    client_id = (await world.register()).json()["client_id"]
    page = await world.browser.get(await world.start(client_id))
    fields = dict(re.findall(r'name=(\w+) value="([^"]*)"', page.text))
    for _ in range(auth_module.MAX_GUESSES):
        await world.browser.post("/signin", data={**fields, "code": "WRONG-WRONG"})
    code = auth_module.new_pair_code(world.store)
    reply = await world.browser.post("/signin", data={**fields, "code": code})
    assert reply.status_code == 400  # start again


async def test_code_does_not_link_accounts(world):
    code = auth_module.new_pair_code(world.store)
    world.store.put("link", digest("one-time"), {"provider": "github"}, ttl=600)
    page = await world.browser.get("/link?code=one-time", follow_redirects=True)
    fields = dict(re.findall(r'name=(\w+) value="([^"]*)"', page.text))
    reply = await world.browser.post("/signin", data={**fields, "code": code})
    assert reply.status_code == 400 and not world.store.all("identity")


async def test_code_needs_pkce_and_works_once(world):
    await world.link()
    client_id, answer = await world.sign_in()
    assert (await world.redeem(client_id, answer["code"], "w" * 64)).status_code == 400
    other = (await world.register()).json()["client_id"]
    assert (await world.redeem(other, answer["code"])).status_code == 400
    assert (await world.redeem(client_id, answer["code"])).status_code == 200
    assert (await world.redeem(client_id, answer["code"])).status_code == 400


async def test_callback_is_one_try_and_bound_to_its_provider(world):
    await world.link()
    client_id = (await world.register()).json()["client_id"]
    query = await world.press(await world.start(client_id))
    assert (await world.come_back(query, "google")).status_code == 400
    assert (await world.come_back(query)).status_code == 303
    assert (await world.come_back(query)).status_code == 400


async def test_refresh_rotates_and_reuse_signs_out(world):
    await world.link()
    client_id, first = await world.tokens()

    async def refresh(token):
        return await world.token(client_id, grant_type="refresh_token", refresh_token=token)

    second = (await refresh(first["refresh_token"])).json()
    assert (await world.mcp(second["access_token"])).status_code == 200
    assert (await refresh(first["refresh_token"])).status_code == 400  # the thief, or the victim
    assert (await world.mcp(second["access_token"])).status_code == 401
    assert (await refresh(second["refresh_token"])).status_code == 400


async def test_unlink_and_signout_work_at_once(world):
    await world.link()
    _, tokens = await world.tokens()
    assert cli.main(["unlink", "github:1001"]) == 0
    assert (await world.mcp(tokens["access_token"])).status_code == 401
    await world.link()
    assert (await world.mcp(tokens["access_token"])).status_code == 401  # not revived
    _, tokens = await world.tokens()
    assert cli.main(["signout"]) == 0
    assert (await world.mcp(tokens["access_token"])).status_code == 401


async def test_tokens_expire(world, monkeypatch):
    await world.link()
    monkeypatch.setattr(auth_module, "ACCESS_TTL", -1)
    _, tokens = await world.tokens()
    assert (await world.mcp(tokens["access_token"])).status_code == 401


async def test_token_for_another_server_is_refused(world):
    client_id = (await world.register()).json()["client_id"]
    location = await world.start(client_id, resource="https://other.example/mcp")
    assert "error=invalid_target" in location


async def test_other_hosts_and_origins_are_refused(world):
    await world.link()
    _, tokens = await world.tokens()
    token = tokens["access_token"]
    assert (await world.mcp(token, Host="evil.example")).status_code == 421
    assert (await world.mcp(token, Origin="https://evil.example")).status_code == 403


async def test_provider_down_or_cancelled(world):
    await world.link()
    world.providers.down = True
    _, answer = await world.sign_in()
    assert answer["error"] == "access_denied" and "secret" not in answer["error_description"]


async def test_nothing_usable_on_disk(world):
    await world.link()
    _, tokens = await world.tokens()
    raw = b"".join(p.read_bytes() for p in store_path().parent.glob("remote.db*"))
    for value in (tokens["access_token"], tokens["refresh_token"], "one-time", "github-secret"):
        assert value.encode() not in raw
    assert store_path().stat().st_mode & 0o077 == 0


async def test_floods_do_not_grow_without_limit(world, monkeypatch):
    monkeypatch.setattr(auth_module, "MAX_WAITING", 5)
    ids = [(await world.register()).json()["client_id"] for _ in range(12)]
    assert len(world.store.all("client")) == 5
    for _ in range(12):
        await world.start(ids[-1])
    assert len(world.auth._waiting) == 5


async def test_memories_over_http_and_locking_the_vault(world, vault):
    vault.add("solders with a Pinecil")
    await world.link()
    _, tokens = await world.tokens()
    session = (await world.mcp(tokens["access_token"])).headers["mcp-session-id"]

    async def list_memories():
        reply = await world.browser.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {tokens['access_token']}",
                "Mcp-Session-Id": session,
                "MCP-Protocol-Version": "2025-06-18",
            },
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "memory_list", "arguments": {}},
            },
        )
        return reply.text

    assert "Pinecil" in await list_memories()
    keys.forget(vault)
    vault.lock()
    locked = await list_memories()
    assert "locked" in locked and "Pinecil" not in locked


async def test_commands(monkeypatch, capsys):
    assert cli.main(["add", "github"]) == 1  # no address yet
    assert cli.main(["url", "https://Mem.example.com/"]) == 0
    monkeypatch.setattr("builtins.input", lambda _: "id")
    monkeypatch.setattr("getpass.getpass", lambda _: "hush")
    assert cli.main(["link", "github"]) == 1  # not set up yet
    assert cli.main(["add", "github"]) == 0
    assert load_credentials("github") == Credentials("id", "hush")
    assert cli.main(["link", "github"]) == 0
    assert cli.main(["accounts"]) == 0
    assert cli.main(["remove", "github"]) == 0
    out = capsys.readouterr().out
    assert f"{URL}/callback/github" in out and f"{URL}/link?code=" in out and "hush" not in out
    for bad in ("http://mem.example.com", "https://mem.example.com/x", "mem.example.com"):
        with pytest.raises(MemlockerError):
            check_url(bad)
