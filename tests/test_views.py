from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import Dummy
from test_plugin import bind, cmd

from astrbot_plugin_role_sign import engine, main, store
from astrbot_plugin_role_sign.providers import UTC8
from astrbot_plugin_role_sign.settings import Settings

pytestmark = pytest.mark.asyncio


def check_time(text):
    assert text.count("北京时间") == 1 and text.endswith("以上时间均为北京时间")


async def test_four_queries(db):
    db.settings = Settings(clock="00:05")
    result = await bind(db)
    assert "角色同步" not in result and "绑定成功" in result
    await bind(db, raw="2:demo")
    await bind(db, "b", "3:demo")
    await cmd(db, "选择 A1 R1")
    with db.db:
        db.disable(2, reason="旧版移除后保留关闭")
    overview = await cmd(db, "账号")
    plans = await cmd(db, "自动")
    detail = await cmd(db, "自动 A1")
    off = await cmd(db, "自动 A2")
    roles = await cmd(db, "角色 A1")
    assert (
        "📋 我的账号" in overview
        and "已选角色：1/3" in overview
        and "自动签到：每天 00:05 · 默认" in overview
    )
    assert (
        "⏰ 自动签到计划" in plans
        and "签到时间：每天 00:05 · 默认" in plans
        and "已选角色" not in plans
    )
    assert "时间来源：全局默认" in detail and "已开启" in detail and "A2" not in detail
    assert (
        "沿用旧版关闭状态" in off
        and "查看角色：/社签 角色 A2" in off
        and "下次签到" not in off
    )
    for text in (overview, plans, detail):
        check_time(text)
        assert (
            "角色同步" not in text
            and "（" not in text
            and "旧版" not in text
            and "A3" not in text
        )
        assert text.count("下次签到") == 1
    for text in (overview, plans):
        assert "自动签到：已关闭" in text
    assert "角色同步：" in roles and "☑ R1" in roles and "□ R2" in roles
    check_time(roles)
    assert "角色同步" not in await cmd(db, "刷新 A1")
    assert not Dummy.calls


@pytest.mark.parametrize("mode", ["开", "默认"])
async def test_overwrite_custom(db, mode):
    await bind(db)
    await cmd(db, "选择 A1 R1")
    await cmd(db, "自动 A1 开 11:37")
    assert "每天 11:37 · 自定义" in await cmd(db, "自动")
    text = await cmd(db, "自动 A1 " + mode)
    assert "全局默认" in text and "08:30" in text and "11:37" not in text
    assert db.account("a", 1)["custom_hm"] == "" and not Dummy.calls


async def test_year_boundary(db, monkeypatch):
    at = datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC8)
    for module in (store, engine, main):
        monkeypatch.setattr(module, "now", lambda: at)
    await bind(db)
    await cmd(db, "选择 A1 R1")
    assert "2027-01-01 08:30" in await cmd(db, "账号")
    assert "角色同步：12-31 23:59" in await cmd(db, "角色 A1")
    at = datetime(2027, 1, 1, 0, 1, tzinfo=UTC8)
    assert "角色同步：2026-12-31 23:59" in await cmd(db, "角色 A1")
    assert "下次签到：01-01 08:30" in await cmd(db, "自动")
    assert "2026-12-31" in await cmd(db, "记录 昨天")
    assert "2026-12-26 至 01-01" in await cmd(db, "记录 7天")
    with db.db:
        db.db.execute("UPDATE accounts SET sync='12-31 22:10'")
    assert "角色同步：12-31 22:10" in await cmd(db, "角色 A1")


async def test_compact_update_and_history(db, monkeypatch):
    await bind(db)
    await cmd(db, "添加 A1 R1 R2")
    change = await cmd(db, "移除 A1 R1")
    assert (
        "现名单：R2" in change
        and "移除：R1" in change
        and "R3" not in change
        and "角色同步" not in change
    )

    async def reward(self, role):
        return "成功", "螺母x100000、宝箱x2"

    monkeypatch.setattr(Dummy, "submit", reward)
    result = await cmd(db, "签到 A1")
    assert "螺母×100000、宝箱×2" in result
    history = await cmd(db, "记录")
    assert "螺母×100000、宝箱×2" in history
    check_time(history)
    assert db.one("SELECT detail FROM ledger")[0] == "螺母x100000、宝箱x2"
    assert store.outcome_text("失败", "Index2") == "失败 · Index2"


async def test_help_and_noop_batch(db):
    assert "自动 A1 默认" not in main.HELP and "自动 全部 默认" not in main.HELP
    assert main.HELP.count("自动 全部 开") == 1 and "（" not in main.HELP
    assert all(
        s in main.HELP
        for s in (
            "60 秒",
            "命令按最新编号执行",
            "选择、添加、移除直接保存，无需确认",
            "新角色不会自动选中",
            "仅清空、解绑、批量开启需在本私聊 60 秒内回复「确认」或「取消」",
            "取消",
            "请勿发送",
            "记录 A1 昨天",
            "记录 A1 7天",
            "记录 A1 2026-12-20",
            "/社签 设置",
        )
    )
    assert len(list(main.chunks(main.HELP))) == 1
    check_time(main.HELP)
    check_time(await cmd(db, "设置"))
    bot = main.RoleSign(None)
    bot.engine = db
    event = SimpleNamespace(send=AsyncMock())
    text = await bot.confirm(event, "a", "批量默认", None)
    assert "没有需要修改" in text and not bot.waiting and not event.send.called
    check_time(text)


async def test_paused_and_expired_detail(db):
    await bind(db)
    await cmd(db, "选择 A1 R2")
    await cmd(db, "自动 A1 开 06:04")
    with db.db:
        db.disable(1, True)
    assert "已暂停 · 需要重登" in await cmd(db, "账号")
    text = await cmd(db, "自动 A1")
    assert "/社签 重登 A1" in text and "06:04" in text and "下次签到" not in text
    await db.bind_raw("a", "a-private", "测试", "", "1:new", db.account("a", 1))
    assert "每天 06:04 · 自定义" in await cmd(db, "自动")
    await cmd(db, "移除 A1 R2")
    assert "等待选角" in await cmd(db, "账号") and "沿用原定时" in await cmd(
        db, "自动 A1"
    )
    assert not Dummy.calls


async def test_invalid_batch_clock(db):
    db.settings = Settings(clock="")
    await bind(db)
    await cmd(db, "选择 A1 R1")
    await cmd(db, "自动 A1 开 09:31")
    fp, ids, text = db.preview("a")
    assert ids == [1] and "09:31" in text and "原自定义计划也将暂停" in text
    assert "默认时间无效" in db.restore_defaults("a", "a-private", fp)
    assert not db.account("a", 1)["due"] and not Dummy.calls
