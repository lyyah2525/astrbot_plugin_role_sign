import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from astrbot_plugin_role_sign.providers import Mi, m, qr
from astrbot_plugin_role_sign.store import Notice

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    "mode", ["web", "web_string", "app_headers", "app_tokens", "web_nested"]
)
async def test_confirmed_to_role_list(db, monkeypatch, mode):
    from astrbot_plugin_role_sign import main

    phases = iter(["Created", "Scanned", "Confirmed"])
    posts = []
    device = None

    async def send(self, request, **kw):
        nonlocal device
        url = str(request.url)
        headers = []
        if request.method == "POST":
            posts.append(url)
        if url == qr.PASSPORT_APP_CREATE_URL:
            device = request.headers["x-rpc-device_id"]
            payload = (
                {
                    "retcode": 0,
                    "data": {
                        "url": "https://user.mihoyo.com/login-platform/mobile.html?tk=fake"
                    },
                }
                if mode.startswith("app")
                else {"retcode": -1}
            )
        elif url == qr.CREATE_QRCODE_URL:
            payload = {
                "retcode": "0",
                "data": {
                    "ticket": "fake",
                    "url": "https://user.mihoyo.com/login-platform/mobile.html?tk=fake",
                },
            }
        elif url in (qr.CHECK_QRCODE_URL, qr.PASSPORT_APP_CHECK_URL):
            assert json.loads(request.content) == {"ticket": "fake"}
            data = {"status": next(phases)}
            if data["status"] == "Confirmed":
                if mode == "app_tokens":
                    data.update(
                        user_info={"aid": 111, "mid": "test"},
                        tokens=[{"token_type": "1", "token": "v2_fake"}],
                    )
                elif mode == "web_nested":
                    data.update(
                        login_data=json.dumps(
                            {
                                "user_info": {"aid": 111},
                                "cookies": {
                                    "cookie_token": "test",
                                    "login_ticket": "temporary",
                                },
                            }
                        )
                    )
                else:
                    headers = [
                        ("set-cookie", "account_id_v2=111; Path=/"),
                        ("set-cookie", "cookie_token_v2=test; HttpOnly; Path=/"),
                    ]
            payload = {"retcode": "0" if mode == "web_string" else 0, "data": data}
        elif url == m.PASSPORT_EXCHANGE_URL and mode == "app_tokens":
            assert request.method == "POST"
            assert json.loads(request.content) == {
                "dst_token_type": 4,
                "mid": "test",
                "src_token": {"token_type": 1, "token": "v2_fake"},
            }
            assert "cookie" not in request.headers
            assert request.headers["x-rpc-device_id"] == device
            payload = {
                "retcode": "0",
                "data": {"token": {"token_type": "4", "token": "test"}},
            }
        elif url == m.ROLES_URL:
            assert request.headers["x-rpc-device_id"] == device
            assert device not in request.headers["cookie"]
            if mode == "app_tokens":
                assert "cookie_token_v2=test" in request.headers["cookie"]
            assert (
                "cookie_token=test" in request.headers["cookie"]
                and "temporary" not in request.headers["cookie"]
            )
            payload = {
                "retcode": 0,
                "data": {
                    "list": [
                        {
                            "game_biz": "hk4e_cn",
                            "game_uid": "12345",
                            "region": "cn_gf01",
                        }
                    ]
                },
            }
        else:
            pytest.fail("unexpected request")
        return httpx.Response(200, request=request, headers=headers, json=payload)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(
        main,
        "asyncio",
        SimpleNamespace(sleep=AsyncMock(), to_thread=main.asyncio.to_thread),
    )
    bot = main.RoleSign(None)
    bot.engine = db
    event = SimpleNamespace(send=AsyncMock(), chain_result=lambda parts: parts)
    result = await bot.authorize(event, "a", "private", ["绑定", "米游社"])
    assert "已选角色：0/1" in result and not db.roles(1, True)
    assert not bot.logins and event.send.await_count == 1
    assert (
        posts.count(
            qr.PASSPORT_APP_CHECK_URL if mode.startswith("app") else qr.CHECK_QRCODE_URL
        )
        == 3
    )
    assert "temporary" not in db.box.decrypt(db.account("a", 1)["credential"]).decode()


@pytest.mark.parametrize(
    "response,expected",
    [
        ({"retcode": -106}, "M01"),
        ({"retcode": 0, "data": {"status": "Canceled"}}, "M02"),
        (None, "M03"),
        ({"retcode": -500, "message": "secret-test-payload"}, "M04"),
        ({"retcode": 0, "data": {"status": "secret-test-payload"}}, "M05"),
        (
            {
                "retcode": 0,
                "data": {"status": "Confirmed", "cookie_token": "secret-test-payload"},
            },
            "M06",
        ),
        ({"retcode": 0, "data": {"status": "Confirmed", "account_id": "1"}}, "M07"),
        (
            {
                "retcode": 0,
                "data": {
                    "status": "Confirmed",
                    "account_id": "1",
                    "user_info": {"aid": 2},
                    "cookie_token": "secret-test-payload",
                },
            },
            "M08",
        ),
        (
            {
                "retcode": 0,
                "data": {
                    "status": "Confirmed",
                    "account_id": "1",
                    "stoken": "v2_fake",
                    "mid": "test",
                },
            },
            "M09-R / V2 / -1",
        ),
        ({"retcode": 1034, "message": "secret-test-payload"}, "M10"),
    ],
)
async def test_safe_diagnostic(db, monkeypatch, caplog, response, expected):
    from astrbot_plugin_role_sign import main

    async def send(self, request, **kw):
        if str(request.url) == m.PASSPORT_EXCHANGE_URL:
            return httpx.Response(
                200,
                request=request,
                json={"retcode": -1, "message": "secret-test-payload"},
            )
        assert str(request.url) == qr.CHECK_QRCODE_URL
        if response is None:
            raise httpx.ReadTimeout("secret-test-payload")
        return httpx.Response(200, request=request, json=response)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(
        Mi,
        "create",
        AsyncMock(
            return_value={
                "ticket": "secret-test-payload",
                "device": "test",
                "qr_url": "https://example.invalid/",
            }
        ),
    )
    monkeypatch.setattr(
        main,
        "asyncio",
        SimpleNamespace(sleep=AsyncMock(), to_thread=main.asyncio.to_thread),
    )
    bot = main.RoleSign(None)
    bot.engine = db
    event = SimpleNamespace(send=AsyncMock(), chain_result=lambda parts: parts)
    with pytest.raises(Notice) as err:
        await bot.authorize(event, "a", "private", ["绑定", "米游社"])
    assert (
        expected in str(err.value)
        and "secret-test-payload" not in str(err.value) + caplog.text
    )
    assert not bot.logins and not db.accounts("a")


@pytest.mark.parametrize(
    "result,code",
    [
        ({"retcode": "-100"}, "M11"),
        ({"retcode": 0, "data": None}, "M12"),
        ({"retcode": 1034}, "M10"),
    ],
)
async def test_rejected_roles_leave_binding_intact(db, monkeypatch, result, code):
    async def send(self, request, **kw):
        assert str(request.url) == m.ROLES_URL
        if "cookie_token=before" in request.headers["cookie"]:
            return httpx.Response(
                200,
                request=request,
                json={
                    "retcode": "0",
                    "data": {
                        "list": [
                            {
                                "game_biz": "hk4e_cn",
                                "region": "cn_gf01",
                                "game_uid": "1",
                            }
                        ]
                    },
                },
            )
        return httpx.Response(200, request=request, json=result)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    with pytest.raises(qr.QRFailure, match=code):
        await db.bind_raw("a", "private", "米游社", "", "stuid=111;cookie_token=bad")
    assert not db.accounts("a")
    await db.bind_raw("a", "private", "米游社", "", "stuid=111;cookie_token=before")
    await db.command("a", "private", ["选择", "A1", "R1"])
    old = db.account("a", 1)
    with pytest.raises(qr.QRFailure, match=code):
        await db.bind_raw(
            "a", "private", "米游社", "", "stuid=111;cookie_token=bad", old
        )
    assert (
        db.account("a", 1)["credential"] == old["credential"]
        and len(db.roles(1, True)) == 1
    )


async def test_bind_rollback(db, monkeypatch):
    monkeypatch.setattr(Mi, "roles", AsyncMock(return_value=[]))

    def broken(*args):
        raise RuntimeError("rollback")

    monkeypatch.setattr(db, "sync", broken)
    with pytest.raises(RuntimeError):
        await db.bind_raw("a", "private", "米游社", "", "stuid=111;cookie_token=test")
    assert not db.accounts("a") and not db.db.in_transaction


async def test_derived_identity_conflict(monkeypatch):
    async def send(self, request, **kw):
        if str(request.url) == m.PASSPORT_EXCHANGE_URL:
            return httpx.Response(
                200,
                request=request,
                json={"retcode": 0, "data": {"uid": "2", "cookie_token": "test"}},
            )
        return httpx.Response(
            200,
            request=request,
            json={
                "retcode": 0,
                "data": {
                    "status": "Confirmed",
                    "account_id": "1",
                    "stoken": "v2_fake",
                    "mid": "test",
                },
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    with pytest.raises(qr.QRFailure, match="M08"):
        await Mi.poll("demo", "demo")
