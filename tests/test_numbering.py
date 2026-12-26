import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import pytest
from astrbot.core.utils.session_waiter import USER_SESSIONS, SessionWaiter
from conftest import Dummy
from test_lan import (
    KEY,
    OWNER,
    assert_released,
    event,
    pair,
    send,
)
from test_plugin import bind, cmd, mock_http

from astrbot_plugin_role_sign.engine import Engine
from astrbot_plugin_role_sign.main import PrivateSession, RoleSign
from astrbot_plugin_role_sign.providers import PROVIDERS, Kuro, k
from astrbot_plugin_role_sign.store import Notice

pytest_plugins = ["test_lan"]
pytestmark = pytest.mark.asyncio


async def wait_for_command(bot, command):
    e = event(command)
    sid = PrivateSession().filter(e)
    task = asyncio.create_task(bot.command(e))
    await asyncio.sleep(0)
    assert sid in USER_SESSIONS and not task.done()
    return e, sid, task


async def answer(context, word="确认"):
    e, sid, task = context
    response = event()
    response.get_message_str = lambda: word
    await SessionWaiter.trigger(sid, response)
    await asyncio.wait_for(task, 2)
    return e.send.call_args.args[0]


async def direct(bot, command):
    e = event(command)
    await asyncio.wait_for(bot.command(e), 2)
    assert PrivateSession().filter(e) not in USER_SESSIONS and not bot.waiting
    assert e.send.await_count == 1
    text = e.send.call_args.args[0]
    assert "回复「确认」" not in text and "核对目标" not in text
    return text


async def setup(db, n=3):
    bot = RoleSign(SimpleNamespace(send_message=AsyncMock()))
    bot.engine = db
    for i in range(n):
        await db.bind_raw(OWNER, "dm:1234", "测试", f"号{i + 1}", f"{i + 1}:demo")
    return bot


async def test_unbind_middle_dm_and_first_write(db):
    bot = await setup(db)
    await bind(db, "other", "5:demo")
    await cmd(db, "选择 A3 R2", OWNER)
    await cmd(db, "自动 A3 开 09:30", OWNER)
    old = db.resolve(OWNER, "A3")
    frozen = db.snapshot(old, auto=True)
    e, sid, task = await wait_for_command(bot, "解绑 A2")
    assert "号2" in e.send.call_args.args[0] and "UID 尾号" in e.send.call_args.args[0]
    result = await answer((e, sid, task))
    assert (
        "A3 → A2 · 测试 · 号3" in result and "A3" not in result.split("当前账号：")[1]
    )
    current = db.resolve(OWNER, "A2")
    assert current["id"] == old["id"] and current["num"] == 2
    assert all(
        old[x] == current[x]
        for x in (
            "credential",
            "generation",
            "due",
            "plan",
            "custom_hm",
            "mode",
            "subject",
        )
    )
    assert db.resolve("other", "A1")["id"] == 4
    assert db.permitted(frozen, frozen.rows[0])
    with pytest.raises(Notice):
        await cmd(db, "角色 A3", OWNER)
    assert "成功" in await direct(bot, "签到 A2 R2")
    assert Dummy.calls == [("3", Dummy.items[1].key)]
    await bot.command(event("签到 A2 R2"))
    assert len(Dummy.calls) == 1
    await bind(db, OWNER, "2:new")
    assert db.resolve(OWNER, "A3")["id"] == 5
    assert "现名单：R1" in await direct(bot, "选择 A3 R1")
    assert [x["num"] for x in db.roles(5, True)] == [1]
    assert len(Dummy.calls) == 1


async def test_role_order_reappear_and_history(db):
    bot = await setup(db, 2)
    original = Dummy.items.copy()
    await cmd(db, "选择 A2 R2 R3", OWNER)
    assert "R2 " in await cmd(db, "签到 A2 R2", OWNER)
    await cmd(db, "移除 A2 R2", OWNER)
    assert [r["num"] for r in db.roles(2, True)] == [3]
    Dummy.items = [original[2], original[0]]
    changed = await cmd(db, "刷新 A2", OWNER)
    assert "原 R2 已失效" in changed and "R3 → R2" in changed
    assert [r["id"] for r in db.roles(2, True)] == [6] and db.roles(2, True)[0][
        "num"
    ] == 2
    hist = await cmd(db, "记录 A2", OWNER)
    assert "已失效 ·" in hist and "R3 " not in hist
    assert "移除：R2" in await direct(bot, "移除 A2 R2")
    assert not db.roles(2, True)
    assert "新增：R2" in await direct(bot, "添加 A2 R2")
    Dummy.items = original[::-1]
    await cmd(db, "刷新 A2", OWNER)
    assert [r["id"] for r in db.roles(2)] == [4, 6, 5] and [
        r["id"] for r in db.roles(2, True)
    ] == [6]
    assert "R3 " in await cmd(db, "记录 A2", OWNER)
    assert "新增：R3" in await direct(bot, "添加 A2 R3")
    assert [r["id"] for r in db.roles(2, True)] == [6, 5]
    assert "已签" in await cmd(db, "签到 A2 R3", OWNER) and len(Dummy.calls) == 1
    assert "R1" in await cmd(db, "角色 A1", OWNER)


@pytest.mark.parametrize("op", ["清空 A2", "解绑 A2"])
async def test_stale_confirm_after_second_shift(db, op):
    bot = await setup(db, 4)
    db.destructive(db.resolve(OWNER, "A1"), "解绑")
    c = await wait_for_command(bot, op)
    db.destructive(db.resolve(OWNER, "A1"), "解绑")
    assert "变化" in await answer(c)
    assert [a["id"] for a in db.accounts(OWNER)] == [3, 4] and not db.roles(3, True)
    assert all(a["mode"] == "follow" for a in db.accounts(OWNER))


async def test_moved_role_selected_directly(db):
    bot = await setup(db, 1)
    Dummy.items.pop(0)
    await direct(bot, "刷新 A1")
    assert "现名单：R1" in await direct(bot, "选择 A1 R1")
    assert [r["id"] for r in db.roles(1, True)] == [2]
    assert not Dummy.calls


@pytest.mark.parametrize(
    "op,expected",
    [
        ("自动 A2 关", "已关闭"),
        ("自动 A2 开", "已开启"),
        ("自动 A2 开 09:15", "09:15"),
        ("刷新 A2", "刷新完成"),
        ("添加 A2 R2", "新增：R2"),
        ("选择 A2 R2", "现名单：R2"),
        ("移除 A2 R1", "移除：R1"),
        ("签到 A2", "成功"),
    ],
)
async def test_first_command_after_shift(db, op, expected):
    bot = await setup(db, 3)
    await cmd(db, "选择 A3 R1", OWNER)
    db.destructive(db.resolve(OWNER, "A1"), "解绑")
    assert expected in await direct(bot, op)
    assert db.resolve(OWNER, "A2")["id"] == 3
    assert bool(Dummy.calls) == op.startswith("签到")


@pytest.mark.parametrize("op", ["清空 A2", "解绑 A2", "自动 全部 开", "自动 全部 默认"])
async def test_original_confirmations_after_shift(db, op):
    bot = await setup(db, 3)
    await cmd(db, "选择 A3 R2", OWNER)
    await cmd(db, "自动 A3 关", OWNER)
    db.destructive(db.resolve(OWNER, "A1"), "解绑")
    context = await wait_for_command(bot, op)
    prompt = context[0].send.call_args.args[0]
    assert "60 秒" in prompt and "号3" in prompt
    await answer(context, "取消")
    assert db.resolve(OWNER, "A2")["mode"] == "off" and db.roles(3, True)
    await answer(await wait_for_command(bot, op))
    assert not bot.waiting and not Dummy.calls
    if op.startswith("清空"):
        assert not db.roles(3, True)
    elif op.startswith("解绑"):
        assert len(db.accounts(OWNER)) == 1
    else:
        assert db.resolve(OWNER, "A2")["mode"] == "follow"


async def test_upgrade_150_pending_flags_are_inert(db, tmp_path):
    await setup(db, 3)
    with db.db:
        db.db.execute("UPDATE accounts SET check_num=1 WHERE id=3")
        db.db.execute("UPDATE roles SET check_num=1 WHERE account=3")
    before = db.resolve(OWNER, "A3")
    db.db.close()
    engine = Engine(tmp_path)
    try:
        bot = RoleSign(None)
        bot.engine = engine
        assert "现名单：R1" in await direct(bot, "选择 A3 R1")
        assert [r["num"] for r in engine.roles(3, True)] == [1]
        assert engine.resolve(OWNER, "A3")["credential"] == before["credential"]
        assert not Dummy.calls and not engine.one("PRAGMA foreign_key_check")
    finally:
        engine.db.close()


async def test_expire_original_web_on_unbind(plugin, db, http):
    await bind(db, OWNER, "10:synthetic")
    await db.bind_raw(OWNER, "dm:1234", "库街区", "测试", "77:test")
    payload = await pair(plugin, http, "重登 A2")
    assert payload and KEY in plugin.portal.pending
    result = await answer(await wait_for_command(plugin, "解绑 A1"))
    assert "A2 → A1" in result
    await assert_released(plugin)
    assert not plugin.logins
    assert db.box.decrypt(db.resolve(OWNER, "A1")["credential"]) == b"77:test"
    assert "重登 A1" in await direct(plugin, "重登 A1")
    assert (await http("/submit", payload))[0] == 410


async def test_no_stale_qr_relogin(db, monkeypatch):
    bot = await setup(db, 2)
    entered = asyncio.Event()
    resume = asyncio.Event()

    async def create():
        entered.set()
        await resume.wait()
        return {"ticket": "dummy", "qr_url": "https://example.invalid"}

    monkeypatch.setattr(Dummy, "qr", True)
    monkeypatch.setattr(Dummy, "create", staticmethod(create), raising=False)
    ev = event("重登 A2")
    run = asyncio.create_task(bot.command(ev))
    await asyncio.wait_for(entered.wait(), 2)
    db.destructive(db.resolve(OWNER, "A1"), "解绑")
    resume.set()
    await run
    assert "变化" in ev.send.call_args.args[0] and not bot.logins
    assert db.box.decrypt(db.resolve(OWNER, "A1")["credential"]) == b"2:demo"


async def test_frozen_task_after_unbind_and_delayed_push(db):
    bot = await setup(db, 3)
    await cmd(db, "选择 A3 R3", OWNER)
    job = db.snapshot(db.resolve(OWNER, "A3"), auto=True)
    db.destructive(db.resolve(OWNER, "A1"), "解绑")
    collected = await bot.automatic(job, collect=True)
    assert "A2 ·" in collected[1]
    db.destructive(db.resolve(OWNER, "A1"), "解绑")
    Dummy.items.pop(0)
    await cmd(db, "刷新 A1", OWNER)
    await bot.notify([collected])
    origin, chain = bot.context.send_message.call_args.args
    text = chain.chain[0].text
    assert "A1 · 测试 · 号3" in text and "R2 其他" in text and origin == "dm:1234"
    assert Dummy.calls == [("3", Dummy.items[1].key)]


async def test_upgrade_noncontiguous_and_restart(db, tmp_path):
    await setup(db, 4)
    await cmd(db, "选择 A4 R2", OWNER)
    await cmd(db, "自动 A4 开 12:31", OWNER)
    a = db.account(OWNER, 4)
    with db.db:
        db.db.execute("DELETE FROM accounts WHERE id=3")
        db.db.execute("DROP TABLE numbering")
        db.db.execute("DROP INDEX role_order")
        for sql in (
            "ALTER TABLE accounts DROP COLUMN check_num",
            "ALTER TABLE roles DROP COLUMN check_num",
            "ALTER TABLE roles DROP COLUMN position",
        ):
            db.db.execute(sql)
    db.db.close()
    for i in range(2):
        e = Engine(tmp_path)
        try:
            now = e.resolve(OWNER, "A3")
            assert (
                now["id"] == 4 and now["num"] == 3 and e.roles(4, True)[0]["num"] == 2
            )
            assert all(
                now[k] == a[k]
                for k in (
                    "due",
                    "credential",
                    "plan",
                    "generation",
                    "custom_hm",
                    "version",
                )
            )
            bot = RoleSign(None)
            bot.engine = e
            ev = event("账号")
            await bot.command(ev)
            assert (
                ev.send.await_count == (2 if i == 0 else 1)
                and "A3 · 测试 · 号4" in ev.send.call_args.args[0]
            )
            assert not e.one("PRAGMA foreign_key_check")
        finally:
            e.db.close()


async def test_kuro_real_adapter_https_and_unbind(plugin, db, http, monkeypatch):
    monkeypatch.setitem(PROVIDERS, "库街区", Kuro)
    seen = []

    def handle(req):
        url = str(req.url)
        seen.append(url)
        if url == k.USER_INFO_URL:
            return {"code": 200, "data": {"mine": {"userId": "demo"}}}
        assert url == k.ROLE_LIST_URL
        game = parse_qs(req.content.decode())["gameId"][0]
        return {
            "code": 200,
            "data": [
                {
                    "roleId": game + "01",
                    "serverId": "s1",
                    "gameId": game,
                    "roleName": "offline",
                }
            ],
        }

    mock_http(monkeypatch, handle)
    payload = await pair(plugin, http, "绑定 库街区 模拟")
    payload["credential"] = "demo"
    result = await send(plugin, http, payload)
    assert "绑定成功" in result and "R1" in result and "R2" in result
    assert len(seen) == 3 and not db.roles(1, True)
    await answer(await wait_for_command(plugin, "解绑 A1"), "取消")
    assert db.accounts(OWNER)
    result = await answer(await wait_for_command(plugin, "解绑 A1"))
    assert "暂无账号" in result and not db.accounts(OWNER) and not db.roles(1)
    assert len(seen) == 3 and not db.one("PRAGMA foreign_key_check")
