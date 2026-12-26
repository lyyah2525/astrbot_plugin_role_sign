import asyncio
import json
from datetime import timedelta
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx
import pytest
from conftest import Dummy

from astrbot_plugin_role_sign.engine import Engine
from astrbot_plugin_role_sign.local_import import owner_key, pickup
from astrbot_plugin_role_sign.providers import (
    AuthError,
    Role,
    k,
    m,
    s,
)
from astrbot_plugin_role_sign.store import Notice, now

pytestmark = pytest.mark.asyncio


async def bind(db, owner="a", raw="1:demo-not-a-real-token"):
    return await db.bind_raw(owner, owner + "-private", "测试", "主号", raw)


async def cmd(db, text, user="a"):
    return await db.command(user, user + "-private", text.split())


async def test_opt_in_only(db):
    assert "已选角色：0/3" in await bind(db)
    await cmd(db, "签到")
    await cmd(db, "刷新 A1")
    assert not Dummy.calls
    with pytest.raises(Notice):
        await cmd(db, "自动 A1 开 08:30")
    assert "现名单：R2" in await cmd(db, "选择 A1 R2")
    assert not Dummy.calls
    with pytest.raises(Notice):
        await cmd(db, "签到 A1 R1")
    await cmd(db, "签到")
    await cmd(db, "签到 A1 R2")
    assert Dummy.calls == [("1", Dummy.items[1].key)]
    assert "苹果" in await cmd(db, "记录")


async def test_atomic_roles(db):
    await bind(db)
    await bind(db, raw="2:other")
    await cmd(db, "选择 A1 R1 R3")
    await cmd(db, "添加 A1 R2 R2")
    await cmd(db, "移除 A1 R3")
    for bad in [
        "选择 A1 R1 R4",
        "选择 A1 R2 R99",
        "移除 A1 R1 R4",
        "选择 A1",
        "签到 A1 R1 R3",
        "签到 R1",
        "自动 A1 开 25:00",
    ]:
        with pytest.raises(Notice):
            await cmd(db, bad)
    assert [r["id"] for r in db.roles(1, True)] == [1, 2]
    await cmd(db, "选择 A1 R3")
    assert [r["id"] for r in db.roles(1, True)] == [3]
    assert not Dummy.calls


async def test_cross_user_and_reauth(db):
    await bind(db)
    await cmd(db, "添加 A1 R2")
    with pytest.raises(Notice):
        await bind(db, "b")
    with pytest.raises(Notice):
        await cmd(db, "角色 A1", "b")
    with pytest.raises(Notice):
        await cmd(db, "签到 A1 R2", "b")
    with pytest.raises(Notice):
        await db.bind_raw("a", "origin", "测试", "", "2:other", db.account("a", 1))
    await db.bind_raw("a", "origin", "测试", "", "1:new", db.account("a", 1))
    assert len(db.roles(1, True)) == 1
    assert b"demo-not-a-real-token" not in (db.folder / "roles.db").read_bytes()


async def test_refresh(db):
    await bind(db)
    await cmd(db, "选择 A1 R2")
    new = Role("g", "s2", "123", "改名")
    Dummy.items = [new, Dummy.items[0], Role("j", "s", "456", "新")]
    assert "改名" in await cmd(db, "刷新 A1")
    assert [r["id"] for r in db.roles(1, True)] == [2]
    Dummy.failure = ValueError("sensitive")
    msg = await cmd(db, "签到")
    assert "sensitive" not in msg and not Dummy.calls and len(db.roles(1, True)) == 1
    Dummy.failure = None
    Dummy.items = Dummy.items[1:]
    await cmd(db, "刷新 A1")
    Dummy.items.append(new)
    await cmd(db, "刷新 A1")
    assert not db.roles(1, True)


async def test_queue_revoke_and_readd(db):
    await bind(db)
    await cmd(db, "选择 A1 R1 R2")
    job = db.snapshot(db.account("a", 1))
    await cmd(db, "移除 A1 R2")
    await cmd(db, "添加 A1 R2 R3")
    await db.run(job)
    assert Dummy.calls == [("1", Dummy.items[0].key)]


async def test_revoke_during_status(db, monkeypatch):
    await bind(db)
    await cmd(db, "选择 A1 R1 R2")

    async def status(self, role):
        if role == Dummy.items[0]:
            await cmd(db, "移除 A1 R1")

    monkeypatch.setattr(Dummy, "status", status)
    await cmd(db, "签到")
    assert Dummy.calls == [("1", Dummy.items[1].key)]


async def test_timeout_reboot(db):
    await bind(db)
    await cmd(db, "添加 A1 R1")
    Dummy.submit_error = httpx.ReadTimeout("demo secret")
    assert "待核实" in await cmd(db, "签到")
    db.db.close()
    e = Engine(db.folder)
    try:
        await cmd(e, "签到")
        assert len(Dummy.calls) == 1
        assert "待核实" in await cmd(e, "记录")
    finally:
        e.db.close()


async def test_auth_failure(db):
    await bind(db)
    await cmd(db, "选择 A1 R1")
    await cmd(db, "自动 A1 开 09:00")
    Dummy.failure = AuthError()
    assert "暂停" in await cmd(db, "签到")
    assert not db.account("a", 1)["due"] and not db.account("a", 1)["active"]
    Dummy.failure = None
    await db.bind_raw("a", "a-private", "测试", "", "1:new", db.account("a", 1))
    assert (
        db.account("a", 1)["due"]
        and db.account("a", 1)["hm"] == "09:00"
        and db.roles(1, True)
    )


async def test_auto_schedule(db):
    await bind(db)
    await cmd(db, "选择 A1 R1")
    await cmd(db, "自动 A1 开 08:30")
    a = db.account("a", 1)
    start = now().fromtimestamp(a["due"], now().tzinfo)
    assert not db.due(start - timedelta(seconds=1))
    scheduled = db.due(start)
    assert len(scheduled) == 1 and not db.due(start)
    job = db.snapshot(scheduled[0], auto=True)
    await cmd(db, "自动 A1 关")
    await db.run(job)
    assert not Dummy.calls
    await cmd(db, "签到")
    assert len(Dummy.calls) == 1
    await cmd(db, "自动 A1 开 08:30")
    assert not db.due(start + timedelta(minutes=5))


async def test_clear_unbind(db):
    await bind(db)
    await cmd(db, "选择 A1 R2")
    await cmd(db, "签到")
    a = db.account("a", 1)
    await cmd(db, "添加 A1 R1")
    with pytest.raises(Notice):
        db.destructive(a, "清空")
    db.destructive(db.account("a", 1), "清空")
    assert not db.roles(1, True)
    db.destructive(db.account("a", 1), "解绑")
    assert not db.roles(1) and not db.accounts("a")
    await bind(db)
    await cmd(db, "添加 A1 R2")
    await cmd(db, "签到")
    assert len(Dummy.calls) == 1


async def test_pickup(db):
    inbox = db.folder / "inbox"
    inbox.mkdir()
    p = inbox / "a.pending"
    p.write_bytes(
        db.box.encrypt(
            json.dumps(
                {"owner": "a", "channel": "库街区", "credential": "test-only"}
            ).encode()
        )
    )
    assert not pickup(db.folder, db.box, "b", "库街区") and not pickup(
        db.folder, db.box, "a", "塔吉多"
    )
    assert pickup(db.folder, db.box, "a", "库街区") == "test-only" and not p.exists()


def mock_http(monkeypatch, handle):
    async def send(client, request, **kw):
        payload = handle(request)
        return httpx.Response(200, json=payload, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)


async def test_mi_http(db, monkeypatch):
    writes = []

    def handle(req):
        if str(req.url) == m.ROLES_URL:
            return {
                "retcode": 0,
                "data": {
                    "list": [
                        {
                            "list": [
                                {
                                    "game_biz": "hk4e_cn",
                                    "game_uid": "111",
                                    "region": x,
                                    "nickname": "同名",
                                }
                                for x in ["cn_gf01", "cn_qd01"]
                            ]
                        }
                    ]
                },
            }
        if req.url.path.endswith("/info"):
            return {"retcode": 0, "data": {"is_sign": False}}
        assert req.method == "POST" and str(req.url) == m.SIGN_URL
        writes.append(json.loads(req.content))
        return {"retcode": 0, "data": {"award": {"name": "demo"}}}

    mock_http(monkeypatch, handle)
    await db.bind_raw("a", "origin", "米游社", "", "stuid=123; cookie_token=demo")
    await cmd(db, "选择 A1 R2")
    await cmd(db, "签到")
    assert writes == [
        {
            "act_id": m.GAME_CONFIG["hk4e_cn"]["act_id"],
            "region": "cn_qd01",
            "uid": "111",
        }
    ]


async def test_kuro_http(db, monkeypatch):
    writes = []

    def handle(req):
        url = str(req.url)
        if url == k.USER_INFO_URL:
            return {"code": 200, "data": {"mine": {"userId": "u1"}}}
        if url == k.ROLE_LIST_URL:
            game = parse_qs(req.content.decode())["gameId"][0]
            return {
                "code": 200,
                "data": [
                    {
                        "roleId": f"{game}01",
                        "serverId": "s1",
                        "gameId": game,
                        "roleName": "demo",
                    }
                ],
            }
        if url == k.SIGN_RECORD_URL:
            return {"code": 200, "data": []}
        assert url == k.SIGN_URL
        writes.append(parse_qs(req.content.decode()))
        return {"code": 200, "data": {}}

    mock_http(monkeypatch, handle)
    await db.bind_raw("a", "origin", "库街区", "", "demo")
    await cmd(db, "选择 A1 R2")
    await cmd(db, "签到")
    assert (
        len(writes) == 1
        and writes[0]["roleId"] == ["301"]
        and writes[0]["serverId"] == ["s1"]
    )


@pytest.mark.parametrize("rid", [1, 3])
async def test_skland_http(db, monkeypatch, rid):
    monkeypatch.setattr(s, "get_cached_device_id", AsyncMock(return_value="device"))
    monkeypatch.setattr(s, "_sync_skland_time", AsyncMock())
    writes = []

    def handle(req):
        if str(req.url) == s.SKLAND_BINDING_URL:
            return {
                "code": 0,
                "data": {
                    "list": [
                        {
                            "appCode": "arknights",
                            "bindingList": [
                                {"uid": "11", "gameId": 1, "nickName": "博士"}
                            ],
                        },
                        {
                            "appCode": "endfield",
                            "bindingList": [
                                {
                                    "roles": [
                                        {"roleId": str(x), "serverId": "22"}
                                        for x in [111, 222]
                                    ]
                                }
                            ],
                        },
                    ]
                },
            }
        if req.method == "GET":
            return {"code": 0, "data": {"records": []}}
        writes.append(req)
        return {"code": 0, "data": {}}

    mock_http(monkeypatch, handle)
    await db.bind_raw(
        "a",
        "origin",
        "森空岛",
        "",
        json.dumps({"userId": "1", "cred": "demo", "token": "demo"}),
    )
    await cmd(db, f"选择 A1 R{rid}")
    await cmd(db, "签到")
    assert len(writes) == 1
    if rid == 1:
        assert json.loads(writes[0].content) == {"uid": "11", "gameId": 1}
    else:
        assert writes[0].headers["sk-game-role"] == "3_222_22" and not writes[0].content


async def test_taygedo_readonly(db, monkeypatch):
    def handle(req):
        assert req.method == "GET" and req.url.path.endswith("getGameRecordCard")
        return {
            "code": 0,
            "data": [{"gameId": "1256", "roleId": "333", "roleName": "demo"}],
        }

    mock_http(monkeypatch, handle)
    result = await db.bind_raw(
        "a", "origin", "塔吉多", "", json.dumps({"uid": "1", "accessToken": "demo"})
    )
    assert "只读" in result and "R1" in result
    with pytest.raises(Notice):
        await cmd(db, "选择 A1 R1")
    assert "无已选" in await cmd(db, "签到")


async def test_risk_no_retry(db, monkeypatch):
    writes = []

    def handle(req):
        if str(req.url) == m.ROLES_URL:
            return {
                "retcode": 0,
                "data": {
                    "list": [
                        {"game_biz": "hk4e_cn", "game_uid": "1", "region": "cn_gf01"}
                    ]
                },
            }
        if req.method == "GET":
            return {"retcode": 0, "data": {"is_sign": False}}
        writes.append(1)
        return {"retcode": 0, "data": {"gt": "test", "challenge": "test"}}

    mock_http(monkeypatch, handle)
    await db.bind_raw("a", "origin", "米游社", "", "stuid=123; cookie_token=demo")
    await cmd(db, "添加 A1 R1")
    assert "暂停" in await cmd(db, "签到")
    await cmd(db, "签到")
    assert writes == [1]


async def test_astrbot(db, monkeypatch, tmp_path):
    from astrbot.api.event import AstrMessageEvent
    from astrbot.core.star.star_handler import star_handlers_registry
    from astrbot.core.utils.session_waiter import USER_SESSIONS, SessionWaiter

    from astrbot_plugin_role_sign.main import (
        PrivateSession,
        RoleSign,
        StarTools,
        qr_bytes,
    )

    monkeypatch.setattr(StarTools, "get_data_dir", lambda name: tmp_path / "real")
    assert qr_bytes("https://example.invalid/").startswith(b"\x89PNG")

    class Event:
        is_at_or_wake_command = True
        unified_msg_origin = "demo:FriendMessage:42"
        plain_result = AstrMessageEvent.plain_result
        make_result = AstrMessageEvent.make_result
        chain_result = AstrMessageEvent.chain_result

        def get_platform_id(self):
            return "demo"

        def get_sender_id(self):
            return "42"

        def is_private_chat(self):
            return self.private

        def get_message_str(self):
            return self.msg

        def stop_event(self):
            pass

        def set_extra(self, *args):
            pass

        async def send(self, result):
            self.out.append(result.chain[0].text)

        def __init__(self, msg, private=True):
            self.msg = msg
            self.out = []
            self.private = private

    bot = RoleSign(None)
    await bot.initialize()
    try:
        handlers = star_handlers_registry.get_handlers_by_module_name(
            RoleSign.__module__
        )
        assert len(handlers) == 1
        e = Event("社签 选择 A1 R1")
        assert handlers[0].event_filters[0].filter(e, {})
        owner = owner_key("demo", "42")
        await bind(bot.engine, owner)
        await bot.command(e)
        assert "已保存" in e.out[0]
        g = Event("社签 签到", False)
        await bot.command(g)
        assert "私聊" in g.out[0] and not Dummy.calls
        for msg in ["取消", "确认"]:
            evt = Event("社签 清空 A1")
            task = asyncio.create_task(bot.command(evt))
            await asyncio.sleep(0)
            sid = PrivateSession().filter(evt)
            assert sid in USER_SESSIONS
            await SessionWaiter.trigger(sid, Event(msg))
            await asyncio.wait_for(task, 2)
            assert bool(bot.engine.roles(1, True)) == (msg == "取消")
    finally:
        await bot.terminate()
    assert not bot.jobs
