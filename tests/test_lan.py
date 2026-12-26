import asyncio
import hashlib
import json
import re
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
import pytest_asyncio
from conftest import Dummy

from astrbot_plugin_role_sign import lan, main
from astrbot_plugin_role_sign.local_import import owner_key
from astrbot_plugin_role_sign.providers import PROVIDERS
from astrbot_plugin_role_sign.settings import Settings

pytestmark = pytest.mark.asyncio
HOST = "192.168.1.20"  # Synthetic TLS identity. Connections use loopback only.
OWNER = owner_key("adapter", "1234")
KEY = (OWNER, "库街区")
FAKE = "77:synthetic-only"


def event(msg="绑定 库街区", *, admin=True, private=True, sender="1234"):
    return SimpleNamespace(
        is_admin=lambda: admin,
        is_private_chat=lambda: private,
        get_sender_id=lambda: sender,
        get_platform_id=lambda: "adapter",
        unified_msg_origin="dm:" + sender,
        get_message_str=lambda: "/社签 " + msg,
        stop_event=lambda: None,
        send=AsyncMock(),
        plain_result=str,
    )


def deposit(db, owner=OWNER, raw=FAKE, channel="库街区"):
    inbox = db.folder / "inbox"
    inbox.mkdir(exist_ok=True)
    file = inbox / "demo.pending"
    file.write_bytes(
        db.box.encrypt(
            json.dumps({"owner": owner, "channel": channel, "credential": raw}).encode()
        )
    )
    return file


@pytest_asyncio.fixture
async def plugin(db, monkeypatch, unused_tcp_port):
    monkeypatch.setitem(PROVIDERS, "库街区", Dummy)
    # Never expose the test server to a real LAN.
    site = lan.web.TCPSite

    def loopback(runner, host, port, **kwargs):
        assert host == "0.0.0.0" and kwargs["ssl_context"]
        return site(runner, "127.0.0.1", port, **kwargs)

    monkeypatch.setattr(lan.web, "TCPSite", loopback)
    bot = main.RoleSign(
        SimpleNamespace(send_message=AsyncMock()),
        {"lan": {"lan_ip": HOST, "lan_port": unused_tcp_port}},
    )
    bot.engine = db
    await bot.portal.prepare(db.folder)
    try:
        yield bot
    finally:
        await bot.terminate()
        assert (
            not bot.logins
            and not bot.portal.pending
            and not bot.jobs
            and not Dummy.calls
        )


@pytest_asyncio.fixture
async def http(plugin, db):
    ca = (db.folder / ("lan-" + HOST) / "trust.cer").read_bytes()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=ca)
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=4), trust_env=False
    ) as session:

        async def request(route, body=None, **headers):
            h = {
                "Host": plugin.portal.authority,
                "Origin": plugin.portal.origin,
                **headers,
            }
            async with session.request(
                "GET" if body is None else "POST",
                f"https://127.0.0.1:{plugin.portal.port}" + route,
                headers=h,
                ssl=ctx,
                server_hostname=HOST,
                json=body,
            ) as resp:
                return resp.status, await resp.text(), resp.headers

        yield request


async def start(bot, msg="绑定 库街区"):
    e = event(msg)
    await bot.command(e)
    text = e.send.call_args.args[0]
    assert "bind.html" not in text and "json" not in text and "/社签 取消" in text
    link = re.search(r"https://[^\s]+", text)[0]
    prefix, ticket = link.split("#")
    assert prefix == bot.portal.origin + "/bind" and len(ticket) == 64
    return {"ticket": ticket, "code": re.search(r"配对码：(\d{6})", text)[1]}


async def pair(bot, http, msg="绑定 库街区"):
    proof = await start(bot, msg)
    status, body, _ = await http("/pair", proof)
    assert status == 200, body
    assert (await http("/pair", proof))[0] == 410
    return {"session": json.loads(body)["session"], "credential": FAKE}


async def send(bot, http, payload):
    status, body, _ = await http("/submit", payload)
    assert status == 202 and payload["credential"] not in body
    await asyncio.gather(*bot.jobs)
    await assert_released(bot)
    # Replay against a new listening cycle must still be rejected.
    await start(bot)
    assert (await http("/submit", payload))[0] == 410
    await bot.command(event("取消"))
    origin, chain = bot.context.send_message.call_args.args
    assert origin == "dm:1234" and payload["credential"] not in chain.chain[0].text
    return chain.chain[0].text


async def test_real_https_flow(plugin, db, http):
    payload = await pair(plugin, http, "绑定 库街区 主号")
    assert "绑定成功" in await send(plugin, http, payload)
    assert db.account(OWNER, 1)["alias"] == "主号" and not db.roles(1, True)
    await db.command(OWNER, "dm:1234", ["选择", "A1", "R1"])
    await db.command(OWNER, "dm:1234", ["自动", "A1", "开", "08:31"])
    before = db.account(OWNER, 1)
    payload = await pair(plugin, http, "重登 A1")
    payload["credential"] = "88:other"
    assert "不一致" in await send(plugin, http, payload)
    assert dict(before) == dict(db.account(OWNER, 1))
    payload = await pair(plugin, http, "重登 A1")
    payload["credential"] = "77:update"
    assert "重登成功" in await send(plugin, http, payload)
    a = db.account(OWNER, 1)
    assert (
        a["custom_hm"] == "08:31"
        and db.roles(1, True)
        and db.box.decrypt(a["credential"]) == b"77:update"
    )


async def test_preview(plugin, http):
    proof = await start(plugin)
    for _ in range(2):
        status, page, headers = await http("/bind")
        assert (
            status == 200
            and "配对码" in page
            and "showOpenFilePicker" not in page
            and proof["ticket"] not in page
        )
        assert (
            headers["Cache-Control"] == "no-store"
            and headers["Referrer-Policy"] == "no-referrer"
        )
    assert (await http("/pair", proof))[0] == 200


async def test_context_and_invalid(plugin, http):
    proof = await start(plugin)
    assert (await http("/pair", proof, Origin="https://example.invalid"))[0] == 403
    assert (await http("/pair", proof, Host="example.invalid"))[0] == 403
    assert (await http("/pair?demo=1", proof))[0] == 403
    assert (await http("/pair", dict(proof, owner="x")))[0] == 400
    assert (await http("/pair", dict(proof, code="bad")))[0] == 401
    assert (await http("/pair", proof))[0] == 200


async def test_pair_limit(plugin, http):
    proof = await start(plugin)
    proof["code"] = "bad"
    for i in range(5):
        assert (await http("/pair", proof))[0] == (401 if i < 4 else 410)
    assert not plugin.portal.pending and not plugin.logins
    await assert_released(plugin)


async def test_race(plugin, http, db):
    payload = await pair(plugin, http)
    # Keep a second request active to test the actual HTTP replay status.
    await plugin.command(event(sender="987"))
    codes = sorted(
        r[0]
        for r in await asyncio.gather(
            http("/submit", payload), http("/submit", payload)
        )
    )
    assert codes == [202, 410] and len(db.accounts(OWNER)) == 1


async def test_stale_relogin(plugin, db, http):
    await db.bind_raw(OWNER, "dm:1234", "库街区", "", FAKE)
    payload = await pair(plugin, http, "重登 A1")
    await db.command(OWNER, "dm:1234", ["选择", "A1", "R1"])
    assert (await http("/submit", payload))[0] == 410 and not plugin.portal.pending


async def test_cancel_origin(plugin, http):
    payload = await pair(plugin, http)
    for wrong in [event("取消", sender="555"), event("取消")]:
        wrong.unified_msg_origin = "other"
        await plugin.command(wrong)
        assert (
            "没有待处理" in wrong.send.call_args.args[0]
            and KEY in plugin.portal.pending
        )
    e = event("取消")
    await plugin.command(e)
    assert "local_import.py" in e.send.call_args.args[0]
    await assert_released(plugin)
    await start(plugin)
    assert (await http("/submit", payload))[0] == 410


async def test_cancel_during_submit(plugin, http, db, monkeypatch):
    entered = asyncio.Event()

    async def wait(self):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(Dummy, "login", wait)
    payload = await pair(plugin, http)
    assert (await http("/submit", payload))[0] == 202
    await asyncio.wait_for(entered.wait(), 1)
    await plugin.command(event("取消"))
    assert not db.accounts(OWNER) and not plugin.context.send_message.called


async def test_expiry(plugin, http):
    proof = await start(plugin)
    plugin.portal.pending[KEY].deadline = 0
    assert (await http("/pair", proof))[0] == 410 and not plugin.logins


async def test_tls_restart(plugin, db, http):
    proof = await start(plugin)
    e = event("证书")
    await plugin.command(e)
    folder = db.folder / ("lan-" + HOST)
    fingerprint = (
        hashlib.sha256((folder / "trust.cer").read_bytes()).hexdigest().upper()
    )
    assert fingerprint in e.send.call_args.args[0]
    assert {x.name for x in folder.iterdir()} == {
        "server.pem",
        "server.key",
        "trust.cer",
    }
    await plugin.terminate()
    assert not plugin.portal.runner
    other = main.RoleSign(
        None, {"lan": {"lan_ip": HOST, "lan_port": plugin.portal.port}}
    )
    other.engine = main.Engine(db.folder)
    try:
        await other.portal.prepare(db.folder)
        assert other.portal.fingerprint == fingerprint and not other.portal.runner
        await start(other)
        assert (await http("/pair", proof))[0] == 410
    finally:
        await other.terminate()


async def assert_released(bot):
    await asyncio.wait_for(bot.portal.wait_idle(), 3)
    assert not bot.portal.runner and not bot.portal.pending
    # Prove the OS really released the listening socket, not just the field.
    check = await asyncio.start_server(
        lambda _r, w: w.close(), "127.0.0.1", bot.portal.port
    )
    check.close()
    await check.wait_closed()


async def test_busy_port(plugin, db):
    previous = await asyncio.start_server(
        lambda _r, w: w.close(), "127.0.0.1", plugin.portal.port
    )
    try:
        e = event()
        await plugin.command(e)
        msg = e.send.call_args.args[0]
        assert (
            "已被占用" in msg
            and str(plugin.portal.port) in msg
            and "https://" not in msg
        )
        assert (
            not plugin.portal.runner and not plugin.portal.pending and not plugin.logins
        )
        assert previous.is_serving() and not db.accounts(OWNER)
    finally:
        previous.close()
        await previous.wait_closed()
    await start(plugin)
    assert plugin.portal.runner


async def test_no_idle_socket(plugin):
    e = event("证书")
    await plugin.command(e)
    assert (
        plugin.portal.fingerprint in e.send.call_args.args[0]
        and plugin.portal.fingerprint
    )
    await assert_released(plugin)
    assert (
        Settings().lan_port == 6199
        and Settings.load({"lan": {"lan_port": 6357}}).lan_port == 6357
    )


async def test_shared_listener(plugin, http):
    first, second = event(), event(sender="2345")
    await asyncio.gather(plugin.command(first), plugin.command(second))
    assert len(plugin.portal.pending) == 2
    runner = plugin.portal.runner
    assert runner and len(runner.sites) == 1
    await plugin.command(event("取消"))
    assert plugin.portal.runner is runner and len(plugin.portal.pending) == 1
    remaining = next(iter(plugin.portal.pending.values()))
    assert (await http("/pair", {"ticket": remaining.ticket, "code": remaining.code}))[
        0
    ] == 200
    await plugin.command(event("取消", sender="2345"))
    await assert_released(plugin)


async def test_timer_closes(plugin, monkeypatch):
    monkeypatch.setattr(lan, "TTL", 0.2)
    expired = asyncio.Event()

    def on_expire(key, p):
        plugin.expire_web(key, p)
        expired.set()

    monkeypatch.setattr(plugin.portal, "expire", on_expire)
    await start(plugin)
    await asyncio.wait_for(expired.wait(), 3)
    assert not plugin.logins
    await assert_released(plugin)


async def test_new_request_during_cleanup(plugin, monkeypatch):
    await start(plugin)
    entered = asyncio.Event()
    resume = asyncio.Event()
    old = plugin.portal.runner
    cleanup = lan.web.AppRunner.cleanup

    async def blocked(runner):
        if runner is old:
            entered.set()
            await resume.wait()
        await cleanup(runner)

    monkeypatch.setattr(lan.web.AppRunner, "cleanup", blocked)
    cancel = asyncio.create_task(plugin.command(event("取消")))
    await asyncio.wait_for(entered.wait(), 2)
    fresh = asyncio.create_task(start(plugin))
    await asyncio.sleep(0)
    resume.set()
    await asyncio.gather(fresh, cancel)
    assert (
        plugin.portal.runner
        and plugin.portal.runner is not old
        and KEY in plugin.portal.pending
    )
    await plugin.command(event("取消"))
    await assert_released(plugin)


async def test_cancel_while_starting(plugin, monkeypatch):
    entered = asyncio.Event()
    resume = asyncio.Event()
    listen = plugin.portal._listen

    async def delayed(folder):
        entered.set()
        await resume.wait()
        await listen(folder)

    monkeypatch.setattr(plugin.portal, "_listen", delayed)
    e = event()
    opening = asyncio.create_task(plugin.command(e))
    await asyncio.wait_for(entered.wait(), 2)
    cancel = asyncio.create_task(plugin.command(event("取消")))
    await asyncio.sleep(0)
    resume.set()
    await asyncio.gather(opening, cancel)
    assert not e.send.called and not plugin.logins
    await assert_released(plugin)


async def test_no_leak_on_send_failure(plugin):
    e = event()
    e.send = AsyncMock(side_effect=OSError("test"))
    with pytest.raises(main.Notice):
        await plugin.authorize(e, OWNER, "dm:1234", ["绑定", "库街区"])
    assert not plugin.logins
    await assert_released(plugin)


async def test_listener_closed_after_rejected_login(plugin, db, http, monkeypatch):
    monkeypatch.setattr(Dummy, "failure", ValueError("offline"))
    payload = await pair(plugin, http)
    assert (await http("/submit", payload))[0] == 202
    await asyncio.gather(*plugin.jobs)
    assert not db.accounts(OWNER)
    await assert_released(plugin)


async def test_shutdown_during_start(plugin, monkeypatch):
    entered = asyncio.Event()
    resume = asyncio.Event()
    listen = plugin.portal._listen

    async def delayed(folder):
        entered.set()
        await resume.wait()
        await listen(folder)

    monkeypatch.setattr(plugin.portal, "_listen", delayed)
    e = event()
    opening = asyncio.create_task(plugin.command(e))
    await asyncio.wait_for(entered.wait(), 2)
    stop = asyncio.create_task(plugin.terminate())
    await asyncio.sleep(0)
    resume.set()
    await asyncio.gather(opening, stop, return_exceptions=True)
    assert stop.exception() is None and not e.send.called and plugin.engine is None
    await assert_released(plugin)


async def test_off_by_default(db):
    bot = main.RoleSign(None)
    bot.engine = db
    await bot.portal.prepare(db.folder)
    e = event()
    await bot.command(e)
    assert "IPv4" in e.send.call_args.args[0] and not bot.portal.runner
    assert not list(db.folder.glob("lan-*"))


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "http://192.168.0.1",
        "8.8.8.8",
        "172.32.0.1",
        "192.168.1.1:6199",
        "0.0.0.0",
        "::1",
        123,
    ],
)
async def test_config_ip(ip):
    cfg = Settings.load({"lan": {"lan_ip": ip}})
    assert not cfg.lan_ip and "lan.lan_ip" in cfg.errors


@pytest.mark.parametrize("port", [443, 65536, True, "6199"])
async def test_config_port(port):
    assert not Settings.load({"lan": {"lan_ip": HOST, "lan_port": port}}).lan_ip


@pytest.mark.parametrize("msg", ["本机 库街区", "本机 重登 A1", "本机 取消", "取消 A1"])
async def test_removed_commands(plugin, db, msg):
    file = deposit(db)
    e = event(msg)
    await plugin.command(e)
    assert (
        "未执行" in e.send.call_args.args[0]
        and file.exists()
        and not plugin.portal.pending
    )


@pytest.mark.parametrize(
    "msg,admin,private",
    [
        ("绑定 库街区", False, True),
        ("绑定 库街区", True, False),
        ("绑定 塔吉多", True, True),
        ("证书", False, True),
    ],
)
async def test_limits(plugin, msg, admin, private):
    e = event(msg, admin=admin, private=private)
    await plugin.command(e)
    assert "https://" not in e.send.call_args.args[0] and not plugin.portal.pending
    await assert_released(plugin)


@pytest.mark.parametrize("relogin", [True, False])
@pytest.mark.parametrize("admin", [True, False])
async def test_terminal_first(plugin, db, admin, relogin):
    if relogin:
        await db.bind_raw(OWNER, "dm:1234", "库街区", "主号", "77:original")
    file = deposit(db)
    e = event("重登 A1" if relogin else "绑定 库街区 主号", admin=admin)
    await plugin.command(e)
    assert ("重登成功" if relogin else "绑定成功") in e.send.call_args.args[0]
    assert (
        not file.exists()
        and not plugin.portal.pending
        and not plugin.portal.runner
        and db.box.decrypt(db.account(OWNER, 1)["credential"]).decode() == FAKE
    )


@pytest.mark.parametrize(
    "owner,channel",
    [
        (owner_key("adapter", "555"), "库街区"),
        (owner_key("other", "1234"), "库街区"),
        (OWNER, "塔吉多"),
    ],
)
async def test_foreign_inbox(plugin, db, owner, channel):
    file = deposit(db, owner, channel=channel)
    await start(plugin)
    await plugin.command(event("取消"))
    assert file.exists() and not db.accounts(OWNER)
