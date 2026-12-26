import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import Dummy
from test_plugin import bind, cmd

from astrbot_plugin_role_sign import engine, main, store
from astrbot_plugin_role_sign.engine import Engine
from astrbot_plugin_role_sign.providers import UTC8, AuthError, Role
from astrbot_plugin_role_sign.settings import Settings

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    at = datetime(2026, 12, 20, 8, 29, 50, tzinfo=UTC8)
    for m in (main, engine, store):
        monkeypatch.setattr(m, "now", lambda: at)

    def move(seconds=10):
        nonlocal at
        at += timedelta(seconds=seconds)
        return at

    return move


async def accounts(db, owners=("a",)):
    for i, owner in enumerate(owners, 1):
        await bind(db, owner, f"{i}:demo")
        await cmd(db, f"选择 A{len(db.accounts(owner))} R1", owner)


def bot_for(db, **messages):
    bot = main.RoleSign(
        SimpleNamespace(send_message=AsyncMock()),
        {"execution": {"spacing": 0}, "messages": messages},
    )
    bot.engine = db
    db.settings = bot.settings
    return bot


async def drain(bot):
    await asyncio.wait_for(asyncio.gather(*bot.jobs), 2)
    assert not bot.jobs


def pushes(bot):
    return [
        (c.args[0], c.args[1].chain[0].text)
        for c in bot.context.send_message.await_args_list
    ]


@pytest.mark.parametrize(
    "delay,startup,expected",
    [(10, False, 1), (69, False, 1), (70, False, 0), (10, True, 0), (86410, True, 0)],
)
async def test_missed(db, clock, delay, startup, expected):
    await accounts(db)
    at = clock(delay)
    assert len(db.queued(at, startup=startup)) == expected
    assert not db.queued(at) and db.account("a", 1)["due"] > at.timestamp()
    assert db.one("SELECT count(*) FROM scheduled")[0] == expected


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "new",
        "role",
        "plan",
        "master",
        "date",
        "unbind",
        "login",
        "expired",
        "clear",
    ],
)
async def test_recover_frozen_queue(db, tmp_path, clock, change):
    await accounts(db)
    await cmd(db, "添加 A1 R2")
    stamp = clock()
    assert len(db.queued(stamp)) == 1
    if change == "role":
        await cmd(db, "移除 A1 R1")
        await cmd(db, "添加 A1 R1 R3")
    if change == "new":
        await cmd(db, "添加 A1 R3")
    if change == "plan":
        await cmd(db, "自动 A1 开 09:15")
    if change in ("clear", "unbind"):
        db.destructive(db.account("a", 1), "清空" if change == "clear" else "解绑")
    if change == "login":
        await db.bind_raw("a", "a-private", "测试", "", "1:new", db.account("a", 1))
    if change == "expired":
        with db.db:
            db.disable(1, True)
    db.db.close()
    at = clock(86400 if change == "date" else 3600)
    e = Engine(tmp_path, Settings(master=change != "master", reward=False))
    try:
        jobs = e.queued(at, startup=True)
        if change not in ("none", "new", "role"):
            assert not jobs and not e.one("SELECT * FROM scheduled")
            return
        assert len(jobs) == 1 and jobs[0].stamp == stamp.timestamp()
        assert [r["id"] for r in jobs[0].rows] == ([2] if change == "role" else [1, 2])
        assert not e.queued(at)
        e.finish(jobs[0])
        assert not e.queued(at, startup=True)
    finally:
        e.db.close()


async def test_reload_during_submit(tmp_path, db, monkeypatch, clock):
    monkeypatch.setattr(main.StarTools, "get_data_dir", lambda _: tmp_path)
    started = asyncio.Event()
    notified = asyncio.Event()
    writes = []

    async def submit(self, role):
        writes.append(role.uid)
        started.set()
        await asyncio.Event().wait()

    async def push(target, message):
        notified.set()

    monkeypatch.setattr(Dummy, "submit", submit)
    bot = bot_for(db)
    await accounts(db)
    bot.dispatch(db.queued(clock()))
    await asyncio.wait_for(started.wait(), 1)
    assert db.one("SELECT state FROM ledger")[0] == "待核实"
    await bot.terminate()
    assert not bot.jobs
    clock(240)
    new = main.RoleSign(
        SimpleNamespace(send_message=AsyncMock(side_effect=push)),
        {"messages": {"policy": "异常"}},
    )
    await new.initialize()
    try:
        await asyncio.wait_for(notified.wait(), 1)
        assert "待核实" in pushes(new)[0][1] and writes == ["123"]
        assert not new.engine.one("SELECT * FROM scheduled")
    finally:
        await new.terminate()
    assert not new.jobs


@pytest.mark.parametrize("merge", [True, False])
async def test_dm_boundaries(db, clock, merge):
    bot = bot_for(db, merge=merge)
    Dummy.items[0] = Role("g", "s", "000001001", "测试")
    await accounts(db, ("a", "a", "b", "a", "a"))
    with db.db:
        db.db.execute("UPDATE accounts SET origin='alternate' WHERE id=4")
        # Distinct timestamp, but still after the 08:29:50 role selection.
        db.db.execute("UPDATE accounts SET due=due-5 WHERE id=5")
    bot.dispatch(db.queued(clock()))
    await drain(bot)
    sent = pushes(bot)
    assert len(sent) == (4 if merge else 5) and len(Dummy.calls) == 5
    for target, text in sent:
        assert text.count("北京时间") == 1 and text.endswith("北京时间")
        assert "2026-12-20" not in text and "12-20 08:" in text
        assert (
            "UID 尾号：1001" in text and "000001001" not in text and "****" not in text
        )
        if target == "b-private":
            assert "A1 ·" in text and "A2 ·" not in text
            continue
        assert ("A3 ·" in text) == (target == "alternate")
        if "A1 ·" in text:
            assert (
                target == "a-private"
                and ("A2 ·" in text) == merge
                and "A4 ·" not in text
            )
            if merge:
                assert "成功 2" in text
        if "A4 ·" in text:
            assert "A2 ·" not in text and "A1 ·" not in text
    assert not db.one("SELECT * FROM scheduled")


async def test_timeout_split(db, clock, monkeypatch):
    assert main.MERGE_TIMEOUT == 120
    monkeypatch.setattr(main, "MERGE_TIMEOUT", 0.04)
    bot = bot_for(db)
    await accounts(db, ("a", "a"))
    release = asyncio.Event()
    sent = asyncio.Event()

    async def status(self, role):
        if self.uid == "2":
            await release.wait()

    monkeypatch.setattr(Dummy, "status", status)
    bot.context.send_message.side_effect = lambda *args: sent.set()
    bot.dispatch(db.queued(clock()))
    await asyncio.wait_for(sent.wait(), 1)
    assert (
        len(pushes(bot)) == 1
        and "A1 ·" in pushes(bot)[0][1]
        and "A2 ·" not in pushes(bot)[0][1]
    )
    release.set()
    await drain(bot)
    assert (
        len(pushes(bot)) == 2
        and "A2 ·" in pushes(bot)[1][1]
        and "A1 ·" not in pushes(bot)[1][1]
    )


@pytest.mark.parametrize("change", ["unbind", "origin", "login"])
async def test_delayed_push_revalidates(db, clock, change):
    bot = bot_for(db)
    await accounts(db, ("a", "a"))
    jobs = db.queued(clock())
    items = [await bot.automatic(job, collect=True) for job in jobs]
    if change == "unbind":
        db.destructive(db.account("a", 1), "解绑")
    if change == "origin":
        db.auto(db.account("a", 1), ["开"], "other")
    if change == "login":
        await db.bind_raw("a", "a-private", "测试", "", "1:new", db.account("a", 1))
    await bot.notify(items)
    expected, absent = ("A1 ·", "A2 ·") if change == "unbind" else ("A2 ·", "A1 ·")
    assert (
        len(pushes(bot)) == 1
        and expected in pushes(bot)[0][1]
        and absent not in pushes(bot)[0][1]
    )


@pytest.mark.parametrize(
    "policy,expiry,failure,count",
    [
        ("全部", True, "expired", 1),
        ("异常", True, "expired", 1),
        ("关闭", True, "expired", 1),
        ("关闭", False, "expired", 0),
        ("异常", False, "normal", 0),
        ("关闭", True, "normal", 0),
        ("全部", True, "normal", 1),
        ("异常", True, "network", 1),
        ("异常", True, "unknown", 1),
        ("全部", True, "cancel", 0),
        ("异常", True, "cancel", 0),
    ],
)
async def test_alerts(db, clock, policy, expiry, failure, count):
    bot = bot_for(db, policy=policy, expiry=expiry, reward=False)
    Dummy.items[0] = Role("g", "s", "000003003", "失败 取消 重登")
    await accounts(db)
    (job,) = db.queued(clock())
    if failure == "expired":
        Dummy.failure = AuthError()
    if failure == "network":
        Dummy.failure = ValueError("internal")
    if failure == "unknown":
        Dummy.submit_error = TimeoutError()
    if failure == "cancel":
        await cmd(db, "自动 A1 关")
    await bot.automatic(job)
    assert not db.one("SELECT * FROM scheduled")
    if failure == "expired":
        assert not db.queued(clock(86400)) and not db.account("a", 1)["active"]
        if count:
            assert "重登 A1" in pushes(bot)[0][1]
    if failure == "normal":
        assert "苹果" in await cmd(db, "记录")
    assert len(pushes(bot)) == count
    for target, text in pushes(bot):
        assert target == "a-private"
        assert "苹果" not in text and "internal" not in text


async def test_delay_revocation_and_both_limits(db, monkeypatch, clock):
    bot = bot_for(db)
    await accounts(db, ("a", "a"))
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def pace():
        waiting.set()
        await release.wait()

    monkeypatch.setattr(db, "pace", pace)
    jobs = db.queued(clock())
    bot.dispatch(jobs)
    await asyncio.wait_for(waiting.wait(), 1)
    await cmd(db, "移除 A1 R1")
    await cmd(db, "添加 A1 R1")
    await cmd(db, "自动 A1 开")
    release.set()
    await drain(bot)
    assert (
        Dummy.calls == [("2", Dummy.items[0].key)]
        and len(pushes(bot)) == 1
        and "A1 ·" not in pushes(bot)[0][1]
    )


async def test_shared_limit(db, tmp_path, monkeypatch, clock):
    db.db.close()
    e = Engine(tmp_path, Settings(concurrency=1, spacing=0))
    started = asyncio.Event()
    release = asyncio.Event()
    visits = []

    async def status(self, role):
        visits.append(self.uid)
        started.set()
        await release.wait()

    monkeypatch.setattr(Dummy, "status", status)
    try:
        await accounts(e, ("a", "a"))
        await cmd(e, "自动 A2 关")
        auto = asyncio.create_task(e.run(e.queued(clock())[0]))
        await asyncio.wait_for(started.wait(), 1)
        manual = asyncio.create_task(cmd(e, "签到 A2"))
        await asyncio.sleep(0)
        assert visits == ["1"] and e.busy == {1, 2}
        release.set()
        await asyncio.gather(auto, manual)
        assert visits == ["1", "2"] and not e.busy
    finally:
        e.db.close()


@pytest.mark.parametrize("interval,minimum,expected", [(1, 3, 3), (6, 1, 6)])
async def test_pacing(db, monkeypatch, clock, interval, minimum, expected):
    db.settings = Settings(interval=interval, spacing=4)
    await accounts(db, ("a", "a"))
    await cmd(db, "添加 A1 R2")
    monkeypatch.setattr(Dummy, "interval", minimum)
    pause = AsyncMock()
    monkeypatch.setattr(
        engine,
        "asyncio",
        SimpleNamespace(
            sleep=pause, get_running_loop=lambda: SimpleNamespace(time=lambda: 100)
        ),
    )
    for job in db.queued(clock()):
        await db.run(job)
    assert [c.args[0] for c in pause.await_args_list] == [expected, 4]
    assert len(Dummy.calls) == 3


async def test_scheduler_loop_and_paused_reload(db, clock, tmp_path, monkeypatch):
    await accounts(db)
    bot = bot_for(db)
    clock()
    bot.spawn(bot.scheduler())
    await asyncio.sleep(0)
    assert db.one("SELECT * FROM scheduled")
    await bot.terminate()
    assert not bot.jobs and not Dummy.calls
    monkeypatch.setattr(main.StarTools, "get_data_dir", lambda name: tmp_path)
    paused = main.RoleSign(None, {"schedule": {"master": False}})
    await paused.initialize()
    try:
        assert not paused.engine.one("SELECT * FROM scheduled")
        assert not paused.engine.account("a", 1)["due"] and not Dummy.calls
    finally:
        await paused.terminate()


@pytest.mark.parametrize("offset", [0, 10, 11])
async def test_reselection_only_at_next_future_slot(db, clock, offset):
    await accounts(db)
    frozen = db.snapshot(db.account("a", 1), auto=True)
    await cmd(db, "移除 A1 R1")
    at = clock(offset)
    await cmd(db, "添加 A1 R2")
    expected = at.replace(hour=8, minute=30, second=0) + timedelta(
        days=int(offset >= 10)
    )
    assert db.account("a", 1)["due"] == expected.timestamp()
    assert not db.queued(at)
    await db.run(frozen)
    assert not Dummy.calls
    (job,) = db.queued(clock(int((expected - at).total_seconds())))
    await db.run(job)
    assert Dummy.calls == [("1", Dummy.items[1].key)]


@pytest.mark.parametrize("offset,expected", [(9, [1, 2]), (10, [1]), (15, [1])])
async def test_late_tick_does_not_sign_new_choices(db, clock, offset, expected):
    await accounts(db)
    clock(offset)
    await cmd(db, "添加 A1 R2")
    (job,) = db.queued(clock(10))
    assert [r["id"] for r in job.rows] == expected
    db.finish(job)
    (tomorrow,) = db.queued(clock(86400))
    assert [r["id"] for r in tomorrow.rows] == [1, 2]
    assert not Dummy.calls


async def test_remove_all_readd_drops_frozen_job(db, clock, tmp_path):
    await accounts(db)
    stamp = clock()
    (old,) = db.queued(stamp)
    await cmd(db, "移除 A1 R1")
    await cmd(db, "添加 A1 R1")
    assert not db.one("SELECT * FROM scheduled")
    await db.run(old)
    db.db.close()
    e = Engine(tmp_path)
    try:
        assert not e.queued(clock(60), startup=True) and not Dummy.calls
        assert e.account("a", 1)["due"] == stamp.timestamp() + 86400
    finally:
        e.db.close()
