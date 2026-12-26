import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import Dummy
from test_plugin import bind, cmd, mock_http

from astrbot_plugin_role_sign.providers import AuthError, Mi, Skland, m, qr, s
from astrbot_plugin_role_sign.store import Notice

pytestmark = pytest.mark.asyncio


async def test_mi_qr_login(monkeypatch):
    def handle(req):
        url = str(req.url)
        if url == qr.PASSPORT_APP_CREATE_URL:
            return {
                "retcode": 0,
                "data": {
                    "url": "https://user.mihoyo.com/login-platform/mobile.html?tk=demo"
                },
            }
        if url == qr.PASSPORT_APP_CHECK_URL:
            return {
                "retcode": 0,
                "data": {
                    "status": "Confirmed",
                    "user_info": {"aid": "111", "mid": "demo"},
                    "tokens": [{"token_type": 1, "token": "demo"}],
                },
            }
        assert url == m.PASSPORT_EXCHANGE_URL
        return {"retcode": 0, "data": {"token": {"token_type": 4, "token": "demo"}}}

    mock_http(monkeypatch, handle)
    data = await Mi.create()
    raw = await Mi.poll(data["ticket"], data["device"])
    session = Mi(raw)
    await session.login()
    assert session.uid == "111" and session.cookies["cookie_token"] == "demo"


async def test_mi_mismatch():
    with pytest.raises(AuthError):
        await Mi("stuid=1;ltuid=2;cookie_token=demo").login()


async def test_mi_renew(monkeypatch):
    def handle(req):
        if str(req.url) == m.PASSPORT_COOKIE_URL:
            return {"retcode": 0, "data": {"uid": "1", "cookie_token": "new"}}
        assert str(req.url) == m.ROLES_URL
        if "cookie_token=new" not in req.headers["cookie"]:
            return {"retcode": -100}
        return {"retcode": 0, "data": {"list": []}}

    mock_http(monkeypatch, handle)
    sess = Mi("stuid=1; cookie_token=old; stoken=demo; mid=demo")
    await sess.login()
    assert await sess.roles() == []
    assert "cookie_token=new" in sess.raw


async def test_skland_qr_login(monkeypatch):
    monkeypatch.setattr(s, "_cached_device_id", None)

    def handle(req):
        url = str(req.url).split("?")[0]
        if req.method == "HEAD":
            return {}
        if req.url.host == s.SKLAND_SM_CONFIG["apiHost"]:
            return {"code": 1100, "detail": {"deviceId": "mock"}}
        return {
            s.SKLAND_SCAN_CREATE_URL: {
                "status": 0,
                "data": {"scanId": "demo", "scanUrl": "https://example.invalid"},
            },
            s.SKLAND_SCAN_STATUS_URL: {"status": 0, "data": {"scanCode": "demo"}},
            s.SKLAND_SCAN_TOKEN_URL: {"status": 0, "data": {"token": "demo"}},
            s.SKLAND_GRANT_CODE_URL: {"status": 0, "data": {"code": "demo"}},
            s.SKLAND_CRED_CODE_URL: {
                "code": 0,
                "data": {"token": "demo", "cred": "demo", "userId": "111"},
            },
        }[url]

    mock_http(monkeypatch, handle)
    data = await Skland.create()
    raw = await Skland.poll(data["ticket"], data["device"])
    session = Skland(raw)
    await session.login()
    assert session.uid == "111"


async def test_stale_login(db):
    with pytest.raises(Notice):
        await db.bind_raw("a", "origin", "测试", "", "1:demo", valid=lambda: False)
    assert not db.accounts("a")


async def test_concurrent_auto_and_manual(db, monkeypatch):
    await bind(db)
    await cmd(db, "选择 A1 R1")
    await cmd(db, "自动 A1 开 08:30")
    job = db.snapshot(db.account("a", 1), auto=True)
    started = asyncio.Event()
    release = asyncio.Event()

    async def status(self, role):
        started.set()
        await release.wait()

    monkeypatch.setattr(Dummy, "status", status)
    task = asyncio.create_task(db.run(job))
    await asyncio.wait_for(started.wait(), 1)
    assert "跳过" in await cmd(db, "签到")
    release.set()
    await task
    assert len(Dummy.calls) == 1


async def test_notify_failure(db):
    from astrbot_plugin_role_sign.main import RoleSign

    ctx = SimpleNamespace(
        send_message=AsyncMock(side_effect=RuntimeError("push unavailable"))
    )
    bot = RoleSign(ctx)
    bot.engine = db
    await bind(db)
    await cmd(db, "添加 A1 R2")
    await cmd(db, "自动 A1 开 06:00")
    await bot.automatic(db.snapshot(db.account("a", 1), auto=True))
    await cmd(db, "签到")
    assert len(Dummy.calls) == 1 and "苹果" in await cmd(db, "记录")
    assert ctx.send_message.await_args.args[0] == "a-private"
