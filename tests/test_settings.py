import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import Dummy
from test_plugin import bind, cmd

from astrbot_plugin_role_sign.engine import Engine
from astrbot_plugin_role_sign.local_import import owner_key
from astrbot_plugin_role_sign.providers import AuthError, Role
from astrbot_plugin_role_sign.settings import Settings
from astrbot_plugin_role_sign.store import Notice, next_time, now

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("legacy", [None, "关闭", "异常", "全部"])
async def test_native_config(tmp_path, monkeypatch, legacy):
    from astrbot.core.config.astrbot_config import AstrBotConfig
    from astrbot.dashboard.services.config_service import validate_config

    from astrbot_plugin_role_sign.main import RoleSign, StarTools

    monkeypatch.delenv("ROLE_SIGN_KEY", raising=False)
    monkeypatch.setattr(StarTools, "get_data_dir", lambda name: tmp_path / "plugin")
    schema = json.loads((ROOT / "_conf_schema.json").read_text())
    assert {
        k: sum(not item.get("invisible") for item in v["items"].values())
        for k, v in schema.items()
        if not v.get("invisible")
    } == {"schedule": 2, "messages": 4, "execution": 3, "history": 1, "lan": 2}
    path = tmp_path / "plugin.json"
    if legacy:
        path.write_text(json.dumps({"notifications": legacy}))
    config = AstrBotConfig(str(path), schema=schema)
    bot = RoleSign(None, config)
    assert bot.settings == Settings(policy=legacy or "全部")
    assert json.loads(path.read_text(encoding="utf-8-sig"))["notifications"] == ""
    edited = json.loads(path.read_text(encoding="utf-8-sig"))
    edited["messages"]["policy"] = "全部" if legacy == "关闭" else "关闭"
    edited["schedule"]["clock"] = "22:30"
    edited["execution"]["concurrency"] = "7"
    errors, normalized = validate_config(edited, schema, is_core=False)
    assert not errors
    config.save_config(normalized)
    bot = RoleSign(None, AstrBotConfig(str(path), schema=schema))
    await bot.initialize()
    try:
        await bot.initialize()
        assert len(bot.jobs) == 1
        assert bot.engine.settings == Settings(
            policy=edited["messages"]["policy"], clock="22:30", concurrency=7
        )
        assert "22:30" in await cmd(bot.engine, "设置")
    finally:
        await bot.terminate()
    assert not bot.jobs


@pytest.mark.parametrize("bad", ["8:30", "24:01", "12:60", "00:00:00", None, 42])
async def test_invalid_config(db, bad):
    db.settings = Settings.load(
        {
            "schedule": {"clock": bad},
            "execution": {"spacing": 31, "concurrency": True, "interval": 0},
            "history": {"days": "0"},
            "messages": {"policy": "invalid"},
        }
    )
    assert db.settings.clock == "" and len(db.settings.errors) == 6
    assert (
        db.settings.days == 90
        and db.settings.concurrency == 3
        and db.settings.policy == "关闭"
    )
    await bind(db)
    assert "已暂停 · 时间无效" in await cmd(db, "选择 A1 R1")
    assert not db.account("a", 1)["due"]
    assert "自定义" in await cmd(db, "自动 A1 开 00:00")
    assert db.account("a", 1)["hm"] == "00:00"


async def test_upgrade_102(db, tmp_path):
    # Recreate the 1.0.2 schema by omitting the new queue and account columns.
    Dummy.items = [Role("g", "s", "000001001", "测试旧昵称000001001")]
    for i in range(1, 5):
        await bind(db, raw=f"{i}:synthetic")
        if i < 4:
            await cmd(db, f"添加 A{i} R1")
    await cmd(db, "签到 A1")
    future = int(next_time("23:12", now()).timestamp())
    original = db.account("a", 1)["credential"]
    with db.db:
        db.db.execute("DROP TABLE scheduled")
        db.db.execute("ALTER TABLE choices DROP COLUMN chosen_at")
        for col in ("mode", "off_reason", "custom_hm"):
            db.db.execute("ALTER TABLE accounts DROP COLUMN " + col)
        db.db.execute("UPDATE accounts SET hm='23:12',due=0, generation=7,plan=6")
        db.db.execute("UPDATE accounts SET due=? WHERE id=1", (future,))
        db.db.execute("UPDATE accounts SET active=0 WHERE id=3")
        db.db.execute("UPDATE accounts SET channel='塔吉多' WHERE id=4")
        db.db.execute("UPDATE roles SET label='测试旧昵称000001001 · ****1001'")
    db.db.close()
    for _ in range(2):
        e = Engine(tmp_path)
        try:
            a, b, c, d = e.accounts("a")
            assert (
                e.key == db.key
                and e.box.decrypt(original) == b"1:synthetic"
                and original == a["credential"]
            )
            assert (
                a["id"],
                a["mode"],
                a["custom_hm"],
                a["due"],
                a["generation"],
                a["plan"],
                a["origin"],
            ) == (1, "custom", "23:12", future, 7, 6, "a-private")
            assert not c["active"] and not any(
                x["due"] or x["mode"] != "off" for x in [b, c, d]
            )
            assert [e.roles(i, True)[0]["id"] for i in (1, 2, 3)] == [1, 2, 3]
            assert "暂不支持" in e.describe(d)
            for text in (await cmd(e, "角色 A1"), await cmd(e, "记录 A1")):
                assert (
                    "UID 尾号：1001" in text
                    and "****" not in text
                    and "000001001" not in text
                )
            assert "苹果" in await cmd(e, "记录 A1")
            assert "已签" in await cmd(e, "签到 A1")
        finally:
            e.db.close()
    assert len(Dummy.calls) == 1


async def test_follow_and_modes(db, tmp_path):
    assert "首次选角后每天 08:30" in await bind(db)
    assert not db.account("a", 1)["due"]
    text = await cmd(db, "选择 A1 R1 R2")
    assert all(
        x in text
        for x in (
            "已选角色：2/3\n自动签到：每天 08:30",
            "北京时间",
            "08:30 · 默认",
            "下次签到",
            "/社签 签到 A1",
            "/社签 自动 A1 关",
        )
    )
    assert not Dummy.calls
    await bind(db, raw="2:demo")
    await cmd(db, "自动 A2 关")
    await cmd(db, "添加 A2 R1")
    assert "关闭原因：手动关闭" in await cmd(db, "自动 A2")
    await bind(db, raw="3:demo")
    await cmd(db, "添加 A3 R1")
    await cmd(db, "自动 A3 开")
    await bind(db, raw="4:demo")
    await cmd(db, "添加 A4 R1")
    await cmd(db, "自动 A4 开 12:17")
    prior = [(a["plan"], a["due"]) for a in db.accounts("a")]
    db.db.close()
    for s, clocks in [
        (Settings(merge=False), ["08:30", "", "08:30", "12:17"]),
        (Settings(clock="07:00"), ["07:00", "", "07:00", "12:17"]),
        (Settings(clock=""), ["", "", "", "12:17"]),
        (Settings(master=False), [""] * 4),
        (Settings(), ["08:30", "", "08:30", "12:17"]),
    ]:
        e = Engine(tmp_path, s)
        try:
            rows = e.accounts("a")
            assert [a["hm"] for a in rows] == clocks
            assert [a["mode"] for a in rows] == [
                "follow",
                "off",
                "follow",
                "custom",
            ] and rows[-1]["custom_hm"] == "12:17"
            if not s.merge:
                assert prior == [(a["plan"], a["due"]) for a in rows]
            if not s.master:
                assert "已暂停 · 总开关关闭" in await cmd(e, "自动")
                assert "成功" in await cmd(e, "签到 A1 R1")
                assert "计划时间：每天 12:17" in await cmd(e, "自动 A4")
                await cmd(e, "自动 A4 开 01:00")
                assert (
                    e.account("a", 4)["custom_hm"] == "01:00"
                    and not e.account("a", 4)["due"]
                )
                await cmd(e, "自动 A4 开 12:17")
        finally:
            e.db.close()
    assert len(Dummy.calls) == 1


@pytest.mark.parametrize("remove", ["R1", "R1 R2"])
async def test_remove_every_role(db, remove):
    await bind(db)
    await cmd(db, "选择 A1 " + remove)
    await cmd(db, "自动 A1 开 07:45")
    frozen = db.snapshot(db.account("a", 1), auto=True)
    result = await cmd(db, "移除 A1 " + remove)
    assert (
        "已移除全部角色" in result
        and "已选角色：0/3" in result
        and "确认" not in result
    )
    result = await cmd(db, "添加 A1 R1 R2")
    assert (
        "自动签到：每天 07:45" in result
        and "07:45 · 自定义" in result
        and db.account("a", 1)["due"] > now().timestamp()
    )
    await db.run(frozen)
    assert not Dummy.calls
    await cmd(db, "自动 A1 默认")
    assert db.account("a", 1)["hm"] == "08:30"
    await cmd(db, "选择 A1 R2 R3")
    assert [r["id"] for r in db.roles(1, True)] == [2, 3]
    with pytest.raises(Notice):
        await cmd(db, "移除 A1 R2 R88")
    assert [r["id"] for r in db.roles(1, True)] == [2, 3]


async def test_relogin_off_and_disappearance(db):
    await bind(db)
    await cmd(db, "添加 A1 R1")
    await cmd(db, "自动 A1 关")
    Dummy.failure = AuthError()
    await cmd(db, "签到 A1")
    Dummy.failure = None
    await db.bind_raw("a", "dm", "测试", "", "1:new", db.account("a", 1))
    assert not db.account("a", 1)["due"]
    await cmd(db, "自动 A1 开")
    item = Dummy.items.pop(0)
    await cmd(db, "刷新 A1")
    assert "已选角色全部失效" in await cmd(db, "自动 A1")
    Dummy.items.append(item)
    await cmd(db, "刷新 A1")
    assert not db.roles(1, True)
    await cmd(db, "添加 A1 R1")
    assert not db.account("a", 1)["due"]


@pytest.mark.parametrize("mutation", ["settings", "member", "plan", "login", "roles"])
async def test_stale_batch(db, mutation):
    await bind(db)
    await cmd(db, "选择 A1 R1")
    await cmd(db, "自动 A1 关")
    fp, ids, text = db.preview("a")
    assert ids == [1] and "1 个将新增有效计划" in text
    if mutation == "settings":
        db.settings = replace(db.settings, master=False)
    if mutation == "member":
        await bind(db, raw="2:demo")
    if mutation == "plan":
        await cmd(db, "自动 A1 开 07:30")
    if mutation == "login":
        await db.bind_raw("a", "dm", "测试", "", "1:new", db.account("a", 1))
    if mutation == "roles":
        await cmd(db, "添加 A1 R2")
    with pytest.raises(Notice):
        db.restore_defaults("a", "dm", fp)
    assert db.account("a", 1)["mode"] != "follow"


@pytest.mark.parametrize("answer", ["确认", "取消", "超时", "重载"])
@pytest.mark.parametrize("verb", ["开", "默认"])
async def test_batch_waiter(db, answer, verb):
    from astrbot.core.utils.session_waiter import USER_SESSIONS, SessionWaiter

    from astrbot_plugin_role_sign.main import PrivateSession, RoleSign

    owner = owner_key("demo", "42")
    for i, user in enumerate([owner, owner, owner, "b"], 1):
        await bind(db, user, f"{i}:demo")
        if i != 3:
            await cmd(db, f"添加 A{len(db.accounts(user))} R1", user)
        if i in (1, 4):
            await cmd(db, f"自动 A{len(db.accounts(user))} 关", user)
    bot = RoleSign(None)
    bot.engine = db

    def event(msg, origin="private"):
        return SimpleNamespace(
            get_sender_id=lambda: "42",
            get_platform_id=lambda: "demo",
            is_private_chat=lambda: True,
            unified_msg_origin=origin,
            get_message_str=lambda: msg,
            send=AsyncMock(),
            plain_result=str,
            stop_event=lambda: None,
        )

    ev = event("社签 自动 全部 " + verb)
    sid = PrivateSession().filter(ev)
    task = asyncio.create_task(bot.command(ev))
    await asyncio.sleep(0)
    assert sid in USER_SESSIONS
    prompt = ev.send.await_args.args[0]
    assert (
        "A1" in prompt
        and "将修改 1 个账号" in prompt
        and "替换自定义时间" in prompt
        and prompt.count("北京时间") == 1
        and prompt.endswith("北京时间")
        and "A4" not in prompt
        and [line.split()[0] for line in prompt.splitlines() if line.endswith("，跳过")]
        == ["A2", "A3"]
        and "已使用默认时间，跳过" in prompt
        and "未选择角色，跳过" in prompt
    )
    await SessionWaiter.trigger(sid, event("确认", "other"))
    assert not task.done() and db.account(owner, 1)["mode"] == "off"
    if answer == "重载":
        await bot.terminate()
        assert task.cancelled() and sid not in USER_SESSIONS and not bot.waiting
        return
    if answer == "超时":
        USER_SESSIONS[sid].session_controller.stop(TimeoutError())
    else:
        await SessionWaiter.trigger(sid, event(answer))
    await asyncio.wait_for(task, 1)
    assert sid not in USER_SESSIONS and not bot.waiting and not Dummy.calls
    assert (
        bool(db.account(owner, 1)["due"]) == (answer == "确认")
        and not db.account("b", 4)["due"]
    )
    if answer == "超时":
        assert "超时" in ev.send.await_args.args[0]


async def test_history(db):
    db.settings = Settings(days=7, reward=False)
    await bind(db)
    await cmd(db, "添加 A1 R1 R2")
    assert "苹果" not in await cmd(db, "签到 A1 R1")
    today = now().date()

    def day(delta):
        return (today - timedelta(days=delta)).isoformat()

    with db.db:
        for offset in (1, 6, 7):
            db.db.execute(
                "INSERT INTO ledger VALUES(?,?,1,'待核实','')",
                (f"old{offset}", day(offset)),
            )
    db.due(now())
    assert db.one("SELECT count(*) FROM ledger")[0] == 3
    current = await cmd(db, "记录")
    assert "暂无本地记录" in current and "苹果" in current
    yesterday = await cmd(db, "记录 A1 昨天")
    assert "待核实" in yesterday and "R2" not in yesterday
    assert yesterday == await cmd(db, "记录 " + day(1))
    summary = await cmd(db, "记录 A1 7天")
    assert (
        (day(6)[5:] if day(6)[:4] == day(0)[:4] else day(6)) in summary
        and "成功 1" in summary
        and "待核实 1" in summary
    )
    for bad in (day(-1), day(7), "8天", "0天", "2025-02-29", "2020", "昨天 今天"):
        with pytest.raises(Notice):
            await cmd(db, "记录 A1 " + bad)
    with pytest.raises(Notice):
        await cmd(db, "记录 A1", "b")


@pytest.mark.parametrize("failure", ["network", "identity", "duplicate"])
async def test_other_communities_relogin_requires_discovery(db, monkeypatch, failure):
    await bind(db)
    await cmd(db, "添加 A1 R2")
    await cmd(db, "自动 A1 开 17:25")
    original = db.account("a", 1)

    async def roles(self):
        if failure == "network":
            raise ValueError("private detail")
        if failure == "identity":
            self.uid = "2"
        if failure == "duplicate":
            return self.items + self.items
        return self.items

    monkeypatch.setattr(Dummy, "roles", roles)
    with pytest.raises(Notice, match="未更新绑定"):
        await db.bind_raw("a", "new", "测试", "", "1:new", original)
    assert dict(original) == dict(db.account("a", 1)) and [
        r["id"] for r in db.roles(1, True)
    ] == [2]
    with pytest.raises(Notice):
        await bind(db, "b", "3:new")
    assert not db.accounts("b") and not Dummy.calls


async def test_help_status_and_suffix(db):
    from astrbot_plugin_role_sign.main import HELP

    await bind(db)
    Dummy.items[0] = Role("g", "s1", "000002002", "测试角色乙000002002")
    text = await bind(db, raw="2:demo")
    assert "/社签 自动 A2 关" in text and "/社签 选择 A2 R1 R2" in text
    assert all("/社签 " + op + " A1 R1 R2" in HELP for op in ("选择", "添加", "移除"))
    assert "空格" in HELP and "替换" in HELP and "追加" in HELP and "全部 开" in HELP
    for text in (
        await cmd(db, "添加 A2 R1"),
        await cmd(db, "角色 A2"),
        await cmd(db, "签到 A2"),
        await cmd(db, "记录 A2"),
    ):
        assert (
            "UID 尾号：2002" in text and "000002002" not in text and "****" not in text
        )
    assert Dummy.calls == [("2", Dummy.items[0].key)]


async def test_admin_copy_matches_config_doc_and_defaults():
    folder = ROOT
    schema = json.loads((folder / "_conf_schema.json").read_text())
    doc = (folder / "docs" / "configuration.md").read_text()
    fields = {
        k: v
        for group in schema.values()
        for k, v in group.get("items", {}).items()
        if not v.get("invisible")
    }
    assert len(fields) == 12
    assert not {"hour", "minute", "default_on", "custom"}.intersection(fields)
    for key, field in fields.items():
        assert field["description"] in doc and field["hint"] in doc
        assert str(field["default"]) == str(getattr(Settings(), key))
        if field["type"] == "bool":
            assert "开启" in field["hint"] and "关闭" in field["hint"]
    assert (
        "不补签" in fields["master"]["hint"] and "手动签到" in fields["master"]["hint"]
    )


@pytest.mark.parametrize(
    "master,mode,expected,time",
    [
        (False, "默认", "总开关关闭", ""),
        (False, "开 09:30", "总开关关闭", ""),
        (True, "默认", "时间来源：全局默认", "08:30"),
        (True, "开", "时间来源：全局默认", "08:30"),
        (True, "开 09:30", "时间来源：自定义", "09:30"),
        (True, "关", "手动关闭", ""),
    ],
)
async def test_plan_copy_matches_effective_state(db, master, mode, expected, time):
    db.settings = Settings(master=master)
    await bind(db)
    await cmd(db, "添加 A1 R1")
    await cmd(db, "自动 A1 " + mode)
    status = await cmd(db, "自动 A1")
    a = db.account("a", 1)
    assert expected in status and bool(time) == bool(a["due"]) and a["hm"] == time
    assert ("下次签到" in status) == bool(time)
    if not master:
        assert "仍可手动签到" in status
    if mode == "默认":
        assert "/社签 自动 A1 关" in await cmd(db, "角色 A1")
    assert not Dummy.calls


@pytest.mark.parametrize(
    "policy,expiry,explanation",
    [
        ("关闭", True, "仍会单独提醒一次"),
        ("关闭", False, "不发送任何自动通知"),
        ("异常", False, "仍计入异常结果"),
        ("全部", True, "不重复通知"),
    ],
)
async def test_notification_description(policy, expiry, explanation):
    assert explanation in Settings(policy=policy, expiry=expiry).summary()


async def test_paused_preview_and_relogin_copy(db):
    db.settings = Settings(master=False)
    await bind(db)
    await bind(db, raw="2:test")
    await cmd(db, "选择 A1 R1")
    await cmd(db, "自动 A1 开 09:30")
    _, ids, text = db.preview("a")
    assert (
        ids == [1]
        and "09:30" in text
        and "0 个将新增有效计划" in text
        and "未选择角色，跳过" in text
        and "总开关关闭" in text
    )
    await cmd(db, "自动 A1 关")
    with db.db:
        db.disable(1, True)
    assert "重登不会自动开启" in await cmd(db, "自动 A1")
    assert not Dummy.calls


@pytest.mark.parametrize(
    "old",
    ["00:00", "08:30", "22:31", "23:59", "00:07", "", "9:30", "24:00", "08：00", 42],
)
async def test_native_clock_upgrade_and_resave(tmp_path, old):
    from astrbot.core.config.astrbot_config import AstrBotConfig
    from astrbot.dashboard.services.config_service import validate_config

    schema = json.loads((ROOT / "_conf_schema.json").read_text())
    path = tmp_path / "clock.json"
    path.write_text(
        json.dumps(
            {
                "notifications": "异常",
                "schedule": {
                    "master": False,
                    "custom": False,
                    "default_on": False,
                    "clock": old,
                },
            }
        )
    )
    expected = old if old in ("00:00", "08:30", "22:31", "23:59", "00:07") else ""
    for _ in range(2):
        cfg = AstrBotConfig(str(path), schema=schema)
        settings = Settings.load(cfg)
        assert (
            not settings.master
            and settings.policy == "异常"
            and settings.clock == expected
        )
        assert bool(settings.errors) == (not expected)
        persisted = json.loads(path.read_text(encoding="utf-8-sig"))
        assert persisted == dict(cfg)
        fields = persisted["schedule"]
        assert not {"default_on", "custom"}.intersection(fields)
        assert fields["clock"] == expected
        if expected:
            assert expected in cfg.schema["schedule"]["items"]["clock"]["options"]
    fields.update(clock="03:05", master=True)
    errors, normalized = validate_config(persisted, cfg.schema, is_core=False)
    assert not errors
    cfg.save_config(normalized)
    assert Settings.load(AstrBotConfig(str(path), schema=schema)) == Settings(
        clock="03:05", policy="异常"
    )


async def test_dropdown_options_and_legacy_precision():
    schema = json.loads((ROOT / "_conf_schema.json").read_text())["schedule"]["items"]
    assert [k for k, v in schema.items() if not v.get("invisible")] == [
        "master",
        "clock",
    ]
    field = schema["clock"]
    assert field["type"] == "string" and field["default"] == "08:30"
    assert field["options"] == [
        f"{h:02}:{m:02}" for h in range(24) for m in range(0, 60, 5)
    ]
    for h in range(24):
        for m in range(60):
            old = {"clock": "split", "hour": f"{h:02}", "minute": f"{m:02}"}
            assert Settings.load({"schedule": old}).clock == f"{h:02}:{m:02}"


@pytest.mark.parametrize(
    "old", ["00:00", "00:05", "08:31", "22:31", "23:59", "23:55", "25:00", "08:", ":00"]
)
async def test_v120_resave_real_dashboard(tmp_path, old):
    from astrbot.core.config.astrbot_config import AstrBotConfig
    from astrbot.dashboard.services.config_service import validate_config

    schema = json.loads((ROOT / "_conf_schema.json").read_text())
    path = tmp_path / "config.json"
    h, m = old.split(":")
    path.write_text(
        json.dumps(
            {"schedule": {"master": False, "clock": "split", "hour": h, "minute": m}}
        )
    )
    expected = old if old not in ("25:00", "08:", ":00") else ""
    for _ in range(2):
        cfg = AstrBotConfig(str(path), schema=schema)
        settings = Settings.load(cfg)
        assert settings.clock == expected and not settings.master
        assert cfg["schedule"] == {
            "master": False,
            "clock": expected,
            "hour": "",
            "minute": "",
        }
        choices = cfg.schema["schedule"]["items"]["clock"]["options"]
        assert len(choices) == 288 + int(bool(expected) and int(m) % 5 != 0)
        assert not expected or expected in choices
        assert len(schema["schedule"]["items"]["clock"]["options"]) == 288
        cfg["messages"]["policy"] = "关闭"
        errors, values = validate_config(dict(cfg), cfg.schema, is_core=False)
        assert not errors
        cfg.save_config(values)
    cfg["schedule"]["clock"] = "16:15"
    cfg.save_config()
    cfg = AstrBotConfig(str(path), schema=schema)
    assert Settings.load(cfg) == Settings(master=False, clock="16:15", policy="关闭")
    assert len(cfg.schema["schedule"]["items"]["clock"]["options"]) == 288


@pytest.mark.parametrize(
    "hour,minute",
    [
        (8, "30"),
        ("00", 30),
        ("8", "30"),
        ("08", "0"),
        ("24", "00"),
        ("00", "60"),
        ("０８", "30"),
        ("00", None),
        ("", ""),
    ],
)
async def test_bad_dropdown_pauses_only_default(db, hour, minute):
    db.settings = Settings.load({"schedule": {"hour": hour, "minute": minute}})
    assert not db.settings.clock and db.settings.errors
    await bind(db)
    await cmd(db, "添加 A1 R1")
    assert not db.account("a", 1)["due"]
    await cmd(db, "自动 A1 开 23:59")
    assert db.account("a", 1)["hm"] == "23:59"
    for time in ("8:30", "08：30", "24:00", "00:60"):
        with pytest.raises(Notice):
            await cmd(db, "自动 A1 开 " + time)
    assert db.account("a", 1)["hm"] == "23:59" and not Dummy.calls


@pytest.mark.parametrize(
    "action", ["before", "after", "empty", "clear", "lost", "default", "custom"]
)
async def test_reselect_after_restart(db, tmp_path, action):
    await bind(db)
    if action == "before":
        await cmd(db, "自动 A1 关")
    await cmd(db, "选择 A1 R1")
    if action == "after":
        await cmd(db, "自动 A1 关")
    if action == "custom":
        await cmd(db, "自动 A1 开 12:31")
    if action == "clear":
        db.destructive(db.account("a", 1), "清空")
    elif action == "lost":
        Dummy.items.pop(0)
        await cmd(db, "刷新 A1")
    else:
        await cmd(db, "移除 A1 R1")
    if action == "empty":
        await cmd(db, "自动 A1 关")
    assert not db.account("a", 1)["due"] and not db.roles(1, True)
    db.db.close()
    e = Engine(tmp_path, Settings(clock="22:02"))
    try:
        assert not e.account("a", 1)["due"]
        second, third = ("R1", "R2") if action == "lost" else ("R2", "R3")
        await cmd(e, f"选择 A1 {second}")
        await cmd(e, f"添加 A1 {third}")
        await cmd(e, f"选择 A1 {third}")
        a = e.account("a", 1)
        expected = {"custom": "12:31", "default": "22:02"}.get(action, "")
        assert a["hm"] == expected and bool(a["due"]) == bool(expected)
        if action in ("before", "after", "empty"):
            assert a["off_reason"] == "手动关闭"
        assert [r["id"] for r in e.roles(1, True)] == [3] and not Dummy.calls
    finally:
        e.db.close()


async def test_upgrade_110_preferences(db, tmp_path):
    for i in range(1, 6):
        await bind(db, raw=f"{i}:demo")
        await cmd(db, f"选择 A{i} R1")
    await cmd(db, "自动 A1 关")
    await cmd(db, "自动 A2 开 02:17")
    await cmd(db, "移除 A3 R1")
    with db.db:
        db.db.execute("UPDATE accounts SET mode='off' WHERE id=3")
        db.db.execute("UPDATE accounts SET mode='on' WHERE id=4")
        db.db.execute("UPDATE accounts SET hm='',due=0 WHERE id=5")
    old = db.account("a", 4)
    db.db.close()
    for _ in range(2):
        e = Engine(
            tmp_path,
            Settings.load(
                {"schedule": {"default_on": False, "custom": False, "clock": "08:30"}}
            ),
        )
        try:
            assert [a["hm"] for a in e.accounts("a")] == [
                "",
                "02:17",
                "",
                "08:30",
                "08:30",
            ]
            assert (
                e.account("a", 4)["plan"] == old["plan"]
                and e.account("a", 4)["due"] == old["due"]
            )
            assert not e.preview("a")[1].count(4)
            await cmd(e, "添加 A3 R1")
            assert not e.account("a", 3)["due"] and not Dummy.calls
        finally:
            e.db.close()
