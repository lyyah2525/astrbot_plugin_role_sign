from urllib.parse import parse_qs

import pytest
from conftest import Dummy
from test_plugin import bind, cmd, mock_http

from astrbot_plugin_role_sign.providers import k, m
from astrbot_plugin_role_sign.store import now

pytestmark = pytest.mark.asyncio


async def test_subject_change_during_discovery(db, monkeypatch):
    await bind(db)
    await cmd(db, "选择 A1 R2")

    async def changed(self):
        self.uid = "2"
        return self.items.copy()

    monkeypatch.setattr(Dummy, "roles", changed)
    assert "暂停" in await cmd(db, "签到")
    assert not Dummy.calls


@pytest.mark.parametrize("info", [{}, {"is_sign": False, "risk_code": 1034}])
async def test_mi_unclear_status_no_write(db, monkeypatch, info):
    writes = []

    def handle(req):
        if req.method == "POST":
            writes.append(req)
        if str(req.url) == m.ROLES_URL:
            return {
                "retcode": 0,
                "data": {
                    "list": [
                        {"game_biz": "hk4e_cn", "game_uid": "1", "region": "cn_gf01"}
                    ]
                },
            }
        return {"retcode": 0, "data": info}

    mock_http(monkeypatch, handle)
    await db.bind_raw("a", "origin", "米游社", "", "stuid=123; cookie_token=demo")
    await cmd(db, "选择 A1 R1")
    result = await cmd(db, "签到")
    assert not writes
    assert ("暂停" if info else "状态未确认") in result


@pytest.mark.parametrize(
    "records", [None, [{}], [{"sigInDate": now().date().isoformat()}]]
)
async def test_kuro_precheck_no_write(db, monkeypatch, records):
    writes = []

    def handle(req):
        url = str(req.url)
        if url == k.USER_INFO_URL:
            return {"code": 200, "data": {"mine": {"userId": "u1"}}}
        if url == k.ROLE_LIST_URL:
            game = parse_qs(req.content.decode())["gameId"][0]
            return {
                "code": 200,
                "data": [{"roleId": "99", "serverId": "s1", "gameId": game}],
            }
        if url == k.SIGN_RECORD_URL:
            return {"code": 200, "data": records}
        writes.append(req)
        return {"code": 200, "data": {}}

    mock_http(monkeypatch, handle)
    await db.bind_raw("a", "origin", "库街区", "", "demo")
    await cmd(db, "选择 A1 R1")
    result = await cmd(db, "签到")
    assert not writes
    assert ("已签" if records and records[0] else "状态未确认") in result
