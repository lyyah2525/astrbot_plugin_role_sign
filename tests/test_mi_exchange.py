"""Synthetic Passport login and renewal: no production credentials or sign calls."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from astrbot_plugin_role_sign.providers import Mi, m, qr
from astrbot_plugin_role_sign.store import Notice

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    "data,headers",
    [
        ({"cookie_token": "fresh"}, {}),
        ({"cookie_token_v2": "fresh", "account_id": 123}, {}),
        ({"uid": "123"}, {"set-cookie": "cookie_token=fresh; Path=/; HttpOnly"}),
        (None, {"set-cookie": "cookie_token_v2=fresh; Path=/; Secure"}),
    ],
)
async def test_legacy_success(monkeypatch, data, headers):
    calls = []

    async def send(self, request, **kw):
        calls.append(str(request.url))
        assert request.method == "GET" and "stuid=123" in request.headers["cookie"]
        assert request.headers["x-rpc-device_id"] == "test-device"
        return httpx.Response(
            200, request=request, headers=headers, json={"retcode": "0", "data": data}
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    result = await qr._complete_signin(
        {"account_id": "123", "stoken": "legacy", "mid": "mid"}, "test-device", None
    )
    session = Mi(result["cookies_str"])
    await session.login()
    assert session.uid == "123" and session.cookies["cookie_token"] == "fresh"
    assert calls == [m.PASSPORT_COOKIE_URL]


async def test_typed_direct_cookie_skips_exchange(monkeypatch):
    async def send(self, request, **kw):
        assert str(request.url) == qr.CHECK_QRCODE_URL
        return httpx.Response(
            200,
            request=request,
            json={
                "retcode": 0,
                "data": {
                    "status": "Confirmed",
                    "user_info": {"aid": 123, "mid": "mid"},
                    "tokens": [
                        {"token_type": 2, "token": "not-cookie"},
                        {"token_type": 1, "token": "session"},
                        {"token_type": 4, "token": "fresh"},
                    ],
                },
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    session = Mi(await Mi.poll("test", "test-device"))
    await session.login()
    assert (
        session.cookies["cookie_token_v2"] == session.cookies["cookie_token"] == "fresh"
    )
    assert session.device == "test-device" and "not-cookie" not in session.raw


@pytest.mark.parametrize(
    "status,payload,headers,diagnostic",
    [
        (403, {}, {}, "M10"),
        (429, {}, {}, "M10"),
        (200, {"retcode": "1034"}, {}, "M10"),
        (200, {"retcode": -3101}, {}, "M10"),
        (
            200,
            {
                "retcode": 0,
                "data": {"challenge": "private-value", "cookie_token": "unsafe"},
            },
            {},
            "M10",
        ),
        (200, {}, {"x-rpc-aigis": "private-value"}, "M10"),
        (
            200,
            {"retcode": "-3260", "message": "private-value"},
            {},
            "M09-R / V2 / -3260",
        ),
        (502, {}, {}, "M09-H / V2 / 502"),
        (200, None, {}, "M09-J / V2"),
        (200, {"retcode": False, "data": {"cookie_token": "fake"}}, {}, "M09-J / V2"),
        (
            200,
            {
                "retcode": 0,
                "data": {"token": {"token_type": 2, "token": "private-value"}},
            },
            {},
            "M09-T / V2",
        ),
        (
            200,
            {
                "retcode": 0,
                "data": {"token": {"token_type": 4, "token": "a;another=b"}},
            },
            {},
            "M09-T / V2",
        ),
        (
            200,
            {"retcode": 0, "data": {"cookie_token": "one"}},
            {"set-cookie": "cookie_token_v2=two"},
            "M09-T / V2",
        ),
        (
            200,
            {
                "retcode": 0,
                "data": {"cookie_token": "one", "account_id": 123, "uid": 456},
            },
            {},
            "M08",
        ),
        (
            200,
            {
                "retcode": 0,
                "data": {"cookie_token": "one", "user_info": {"mid": "other"}},
            },
            {},
            "M08",
        ),
        (
            200,
            {"retcode": 0, "data": {"cookie_token": "one"}},
            {"set-cookie": "account_id_v2=456; Path=/"},
            "M08",
        ),
        ("timeout", None, {}, "M09-S / V2"),
        ("offline", None, {}, "M09-N / V2"),
    ],
)
async def test_failed_relogin_never_retries_or_writes(
    db, monkeypatch, caplog, status, payload, headers, diagnostic
):
    from astrbot_plugin_role_sign import main

    calls = []

    async def send(self, request, **kw):
        url = str(request.url)
        calls.append(url)
        if url == m.ROLES_URL:
            assert "cookie_token=before" in request.headers["cookie"]
            return httpx.Response(
                200,
                request=request,
                json={
                    "retcode": 0,
                    "data": {
                        "list": [
                            {
                                "game_biz": "hk4e_cn",
                                "region": "cn_gf01",
                                "game_uid": "789",
                            }
                        ]
                    },
                },
            )
        if url == qr.CHECK_QRCODE_URL:
            return httpx.Response(
                200,
                request=request,
                json={
                    "retcode": 0,
                    "data": {
                        "status": "Confirmed",
                        "user_info": {"aid": 123, "mid": "mid"},
                        "stoken": "v2_private-value",
                    },
                },
            )
        assert url == m.PASSPORT_EXCHANGE_URL and request.method == "POST"
        if status == "timeout":
            raise httpx.ReadTimeout("private-value")
        if status == "offline":
            raise httpx.ConnectError("private-value")
        if payload is None:
            return httpx.Response(status, request=request, content=b"private-value")
        return httpx.Response(status, request=request, json=payload, headers=headers)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    await db.bind_raw("a", "p", "米游社", "old", "stuid=123;cookie_token=before")
    await db.command("a", "p", ["选择", "A1", "R1"])
    old = dict(db.account("a", 1))
    monkeypatch.setattr(
        Mi,
        "create",
        AsyncMock(
            return_value={
                "ticket": "private-value",
                "device": "test-device",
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
        await bot.authorize(event, "a", "p", ["重登", "A1"])
    assert f"[{diagnostic}]" in str(err.value)
    assert "private-value" not in str(err.value) + caplog.text
    assert calls == [m.ROLES_URL, qr.CHECK_QRCODE_URL, m.PASSPORT_EXCHANGE_URL]
    assert dict(db.account("a", 1)) == old and len(db.roles(1, True)) == 1
    assert not bot.logins


@pytest.mark.parametrize(
    "mode", ["success", "conflict", "refused", "bad_roles", "duplicate", "challenge"]
)
async def test_renew_saved_v2_session(db, monkeypatch, mode):
    calls = []

    async def send(self, request, **kw):
        url = str(request.url)
        calls.append(url)
        assert request.headers["x-rpc-device_id"] == "scan-device"
        if url == m.ROLES_URL:
            assert "scan-device" not in request.headers["cookie"]
            if len(calls) == 2:
                payload = {"retcode": "-100"}
                if mode == "challenge":
                    payload["data"] = {"challenge": "stop"}
            else:
                if len(calls) > 2:
                    assert (
                        "cookie_token=fresh" in request.headers["cookie"]
                        and "cookie_token_v2=fresh" in request.headers["cookie"]
                    )
                payload = {"retcode": 0, "data": {"list": []}}
                if mode == "duplicate" and len(calls) > 2:
                    payload["data"]["list"] = [
                        {"game_biz": "hk4e_cn", "region": "cn_gf01", "game_uid": "789"}
                    ] * 2
                if mode == "bad_roles" and len(calls) > 2:
                    payload["data"] = None
        else:
            assert url == m.PASSPORT_EXCHANGE_URL and request.method == "POST"
            assert json.loads(request.content)["src_token"] == {
                "token": "v2_old",
                "token_type": 1,
            }
            payload = {"retcode": 0, "data": {"token": {"token": "fresh"}}}
            if mode == "conflict":
                payload["data"]["user_info"] = {"aid": 456}
            if mode == "refused":
                payload = {"retcode": -100}
        return httpx.Response(200, request=request, json=payload)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    raw = json.dumps(
        {
            "cookies": "account_id_v2=123;cookie_token_v2=old;stoken_v2=v2_old;mid=mid",
            "device": "scan-device",
        }
    )
    await db.bind_raw("a", "p", "米游社", "", raw)
    old = db.account("a", 1)
    await db.command("a", "p", ["刷新", "A1"])
    current = db.account("a", 1)
    if mode == "success":
        session = Mi(db.box.decrypt(current["credential"]).decode())
        await session.login()
        assert (
            session.device == "scan-device"
            and session.cookies["cookie_token"] == "fresh"
        )
    else:
        assert current["credential"] == old["credential"]
        if mode not in ("bad_roles", "duplicate"):
            assert not current["active"]
    expected = [m.ROLES_URL, m.ROLES_URL]
    if mode != "challenge":
        expected.append(m.PASSPORT_EXCHANGE_URL)
    if mode in ("success", "bad_roles", "duplicate"):
        expected.append(m.ROLES_URL)
    assert calls == expected


@pytest.mark.parametrize(
    "status,payload",
    [
        (403, {}),
        (429, {}),
        (200, {"retcode": 1034}),
        (200, {"retcode": 0, "data": {"risk_code": 1}}),
    ],
)
async def test_qr_creation_stops_on_challenge(monkeypatch, status, payload):
    calls = []

    async def send(self, request, **kw):
        calls.append(str(request.url))
        return httpx.Response(status, request=request, json=payload)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    with pytest.raises(qr.QRFailure, match="M10"):
        await Mi.create()
    assert calls == [qr.PASSPORT_APP_CREATE_URL]
