"""Community sessions expose read-only discovery and exactly one targeted write."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from . import kuro as k
from . import miyoushe as m
from . import miyoushe_qr as qr
from . import skland as s
from . import taygedo as t
from .constants import UTC8
from .transport import create_community_client


class AuthError(Exception):
    pass


class ValidationRequired(AuthError):
    pass


def ident(value):
    if (
        not isinstance(value, (str, int))
        or isinstance(value, bool)
        or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,96}", str(value))
    ):
        raise ValueError("missing identity")
    return str(value)


def safe(value):
    return re.sub(
        r"[\x00-\x1f\x7f\[\]<>@\u202a-\u202e\u2066-\u2069]", "", str(value or "")
    )[:70]


def role_label(title, uid):
    # Some upstream nicknames are the raw role ID.
    name = safe(str(title).replace(uid, "角色") if len(uid) > 4 else title)
    return f"{name} · UID 尾号：{uid[-4:]}"


@dataclass(frozen=True)
class Role:
    game: str
    region: str
    uid: str
    title: str
    extra: object = None

    def __post_init__(self):
        for field in (self.game, self.region, self.uid):
            ident(field)

    @property
    def key(self):
        return json.dumps([self.game, self.region, self.uid], separators=(",", ":"))

    @property
    def label(self):
        return role_label(self.title, self.uid)


def sequence(rows):
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise ValueError("invalid list")
    return rows


class Session:
    readonly = False
    interval = 1
    qr = False

    def __init__(self, raw):
        self.raw = raw

    async def status(self, role):
        return None

    async def submit(self, role):
        raise NotImplementedError("此社区只读")


class Mi(Session):
    create = staticmethod(qr.create_qr_login)
    qr = True

    @staticmethod
    async def poll(ticket, device):
        result = await qr.check_qr_status(ticket, device)
        if result["status"] in ("Init", "Scanned"):
            return None
        if result["status"] != "Confirmed" or not result.get("cookies_str"):
            raise AuthError
        return json.dumps(
            {"cookies": result["cookies_str"], "device": device}, separators=(",", ":")
        )

    async def login(self):
        # v1.0.0/1 stored a plain cookie string inside the encrypted column.
        # New QR logins also retain the device ID, never as an HTTP cookie.
        stored = (
            json.loads(self.raw) if self.raw.startswith("{") else {"cookies": self.raw}
        )
        m.validate_miyoushe_cookie(stored["cookies"])
        session = m.prepare_miyoushe_session(stored["cookies"])
        self.uid = ident(session.uid)
        self.device = ident(stored.get("device") or session.device_id)
        self.cookies = session.cookies.copy()
        ids = {self.cookies[key] for key in qr._UID_KEYS if self.cookies.get(key)}
        mids = {self.cookies[key] for key in qr._MID_KEYS if self.cookies.get(key)}
        if ids != {self.uid} or len(mids) > 1:
            raise AuthError
        m._ensure_uid_aliases(self.cookies, self.uid)
        self.cookies.pop("login_ticket", None)
        self._save_session()
        if not self.cookies.get("cookie_token"):
            await self.renew()

    def _save_session(self):
        self.cookie_string = m._build_cookie_str(self.cookies)
        self.raw = json.dumps(
            {"cookies": self.cookie_string, "device": self.device},
            separators=(",", ":"),
        )

    async def renew(self):
        stoken = self.cookies.get("stoken_v2") or self.cookies.get("stoken")
        if not (stoken and self.cookies.get("mid")):
            raise AuthError
        v2 = bool(self.cookies.get("stoken_v2")) or stoken.startswith("v2_")
        try:
            value = await m.derive_miyoushe_cookie_token(
                stoken, self.cookies["mid"], self.uid, device=self.device, v2=v2
            )
        except m.ExchangeError as exc:
            if exc.code == "M10":
                raise ValidationRequired from None
            if exc.code in ("M08", "M09-R"):
                raise AuthError from exc
            raise
        self.cookies["cookie_token"] = value
        if v2 or "cookie_token_v2" in self.cookies:
            m.with_v2_aliases(self.cookies, self.uid)
        self._save_session()

    def headers(self, cfg=None, body=""):
        return {
            **m.BASE_HEADERS,
            "DS": m._generate_ds(body=body),
            "x-rpc-device_id": self.device,
            **(cfg or {}).get("extra_headers", {}),
        }

    async def roles(self):
        for attempt in range(2):
            async with create_community_client(cookies=self.cookies) as client:
                response = await client.get(m.ROLES_URL, headers=self.headers())
                if m.restricted_response(response):
                    raise ValidationRequired
                rsp = response.raise_for_status().json()
            if m.requires_verification(rsp):
                raise ValidationRequired
            if rsp.get("retcode") not in (-100, "-100"):
                break
            if attempt:
                raise AuthError
            await self.renew()
        if rsp.get("retcode") not in (0, "0") or isinstance(rsp.get("retcode"), bool):
            raise ValueError
        roles = []
        for item in sequence(rsp["data"]["list"]):
            for row in sequence(item.get("list", [item])):
                game = row.get("game_biz") or item.get("game_biz")
                if not game:
                    raise ValueError
                if game not in m.GAME_CONFIG:
                    continue
                title = " · ".join(
                    [
                        m.GAME_CONFIG[game]["name"],
                        safe(row.get("region_name") or row.get("region")),
                        safe(row.get("nickname")),
                    ]
                )
                roles.append(
                    Role(game, ident(row["region"]), ident(row["game_uid"]), title)
                )
        return roles

    async def status(self, role):
        cfg = m.GAME_CONFIG[role.game]
        info = await m._fetch_miyoushe_sign_info(
            self.cookie_string, cfg, role.region, role.uid, device_id=self.device
        )
        if not info or info.get("is_sign") not in (False, 0, "0", True, 1, "1"):
            raise ValueError("签到状态不明确")
        if (
            info.get("gt")
            or info.get("challenge")
            or info.get("risk_code") not in (None, "", 0, "0")
        ):
            raise ValidationRequired
        if info["is_sign"] in (False, 0, "0"):
            return None
        days = m._parse_miyoushe_sign_day(info.get("total_sign_day"))
        reward = await m._fetch_miyoushe_sign_reward(
            self.cookie_string, cfg, days, device_id=self.device
        )
        return "已签", reward

    async def submit(self, role):
        cfg = m.GAME_CONFIG[role.game]
        body = json.dumps(
            {"act_id": cfg["act_id"], "region": role.region, "uid": role.uid},
            separators=(",", ":"),
        )
        async with create_community_client(cookies=self.cookies) as client:
            response = await client.post(
                cfg["sign_url"], headers=self.headers(cfg, body), content=body
            )
            rsp = response.raise_for_status().json()
        data = rsp.get("data") or {}
        code = rsp["retcode"]
        if (
            code == 1034
            or data.get("gt")
            or data.get("challenge")
            or data.get("risk_code") not in (None, "", 0, "0")
        ):
            raise ValidationRequired
        if code == -100:
            raise AuthError
        if code == -5003:
            return "已签", ""
        if code != 0:
            return "失败", "社区拒绝请求"
        award = data.get("award") or {}
        reward = f"{award['name']}×{award.get('cnt', 1)}" if award.get("name") else ""
        if not reward:
            try:
                reward = (await self.status(role) or ("", ""))[1]
            except Exception:  # noqa: BLE001 - a reward lookup must not invalidate an acknowledged write
                return "成功", "奖励详情未返回"
        return "成功", reward


class Skland(Session):
    qr = True
    create = staticmethod(s.create_skland_qr_login)

    @staticmethod
    async def poll(ticket, device):
        result = await s.check_skland_qr_status(ticket, device)
        if result["status"] in ("Init", "Scanned"):
            return None
        if result["status"] != "Confirmed":
            raise AuthError
        return await s.finalize_skland_qr_login(result["scan_code"])

    async def login(self):
        async with create_community_client() as client:
            self.device = await s.get_cached_device_id(client=client)
            self.cred = await s.prepare_skland_session_credential(
                client, self.raw, self.device
            )
            self.uid = ident(self.cred["userId"])

    async def roles(self):
        async with create_community_client() as client:
            for attempt in range(2):
                try:
                    data = await s.fetch_skland_binding_payload(
                        client,
                        cred=self.cred["cred"],
                        sign_token=self.cred["token"],
                        device_id=self.device,
                    )
                    break
                except s.SklandAuthenticationError:
                    if attempt:
                        raise AuthError from None
                    try:
                        self.cred = await s.refresh_skland_session_credential(
                            client, self.cred, self.device
                        )
                    except (ValueError, s.SklandAuthenticationError):
                        if not self.cred.get("oauthToken"):
                            raise AuthError from None
                        self.cred = await s.prepare_skland_session_credential(
                            client, {"oauthToken": self.cred["oauthToken"]}, self.device
                        )
                    if self.cred["userId"] != self.uid:
                        raise AuthError from None
                    self.raw = s.serialize_skland_credential(self.cred)
        groups = data["data"]
        if isinstance(groups, dict):
            groups = [groups] if "appCode" in groups else groups["list"]
        result = []
        for group in sequence(groups):
            game = group.get("appCode") or group.get("app_code")
            if not game:
                raise ValueError
            if game not in ("arknights", "endfield"):
                continue
            for item in sequence(group.get("bindingList", group.get("binding_list"))):
                if game == "arknights":
                    game_id = s._get_arknights_game_id(item)
                    title = f"明日方舟 · {item.get('channelName') or game_id} · {item.get('nickName', '')}"
                    result.append(
                        Role(
                            game,
                            ident(game_id),
                            ident(item["uid"]),
                            title,
                            {"gameId": game_id, "uid": item["uid"]},
                        )
                    )
                else:
                    for row in sequence(item["roles"]):
                        title = f"终末地 · {row.get('serverName') or row['serverId']} · {row.get('nickname', '')}"
                        result.append(
                            Role(
                                game,
                                ident(row["serverId"]),
                                ident(row["roleId"]),
                                title,
                            )
                        )
        return result

    def headers(self, url, payload):
        return s.build_skland_signed_headers(
            self.cred["token"],
            path=urlsplit(url).path,
            body_or_query=payload,
            device_id=self.device,
            headers=s._skland_credential_headers(self.cred["cred"]),
        )

    async def status(self, role):
        if role.game == "arknights":
            url = s.SKLAND_ARKNIGHTS_SIGN_URL
            query = f"uid={role.uid}&gameId={role.region}"
            async with create_community_client() as client:
                data = s._parse_json_object(
                    await client.get(
                        url + "?" + query, headers=self.headers(url, query)
                    )
                )
            today = datetime.fromtimestamp(s._skland_time(), UTC8).date()
            for row in sequence(data["data"]["records"]):
                if datetime.fromtimestamp(int(row["ts"]), UTC8).date() == today:
                    return "已签", ""
        return None

    async def submit(self, role):
        if role.game == "arknights":
            url = s.SKLAND_ARKNIGHTS_SIGN_URL
            body = json.dumps(role.extra)
            headers = self.headers(url, body)
            fmt = s._format_skland_arknights_awards
        elif role.game == "endfield":
            url, body = s.SKLAND_ENDFIELD_SIGN_URL, ""
            headers = self.headers(url, body)
            headers.update(
                {
                    "sk-game-role": f"3_{role.uid}_{role.region}",
                    "referer": "https://game.skland.com/",
                    "origin": "https://game.skland.com",
                }
            )
            fmt = s._format_skland_endfield_awards
        else:
            raise ValueError
        async with create_community_client() as client:
            data = s._parse_json_object(
                await client.post(url, headers=headers, content=body),
                allow_already_signed=True,
            )
        if s.is_skland_already_signed(data):
            return "已签", ""
        if data["code"] != 0:
            return "失败", "社区拒绝请求"
        return "成功", fmt(data.get("data") or {})


class Kuro(Session):
    interval = 3

    async def login(self):
        self.args = k.parse_kuro_credential(self.raw)
        async with create_community_client() as client:
            self.uid = ident((await k._get_user_info(*self.args, client))["userId"])

    async def roles(self):
        result = []
        async with create_community_client() as client:
            for game in k.GAME_CONFIG:
                resp = await client.post(
                    k.ROLE_LIST_URL,
                    headers=k._kuro_request_headers(k.BBS_HEADERS, *self.args),
                    data={"gameId": game, "userId": self.uid},
                )
                obj = k._safe_json(resp)
                k._raise_kuro_response_error(resp, obj, "读取角色")
                rows = k._extract_kuro_role_records(obj["data"])
                if not rows and obj["data"] != []:
                    value = obj["data"]
                    if not isinstance(value, dict) or not any(
                        value.get(key) == []
                        for key in ("list", "roles", "roleList", "role_list", "data")
                    ):
                        raise ValueError("角色列表不完整")
                for row in rows:
                    item = k._normalise_kuro_role(row, game)
                    if not item:
                        raise ValueError
                    title = f"{item['gameName']} · {item.get('serverName') or item['serverId']} · {item.get('roleName', '')}"
                    result.append(
                        Role(
                            game, ident(item["serverId"]), ident(item["roleId"]), title
                        )
                    )
        return result

    async def status(self, role):
        async with create_community_client() as client:
            reward = await k._get_kuro_sign_reward(
                *self.args,
                role.game,
                role.region,
                role.uid,
                self.uid,
                client,
                strict=True,
            )
        return ("已签", reward) if reward else None

    async def submit(self, role):
        token, device, distinct = self.args
        async with create_community_client() as client:
            data = await k._do_sign(
                token,
                device,
                role.game,
                role.region,
                role.uid,
                self.uid,
                "",
                k.GAME_CONFIG[role.game],
                client,
                distinct_id=distinct,
            )
        return {"成功": "成功", "已签到": "已签"}[data["status"]], data.get(
            "reward", ""
        )


class Taygedo(Session):
    readonly = True

    async def login(self):
        data = t.parse_taygedo_credential(self.raw)
        if not data.get("accessToken") or not data.get("uid"):
            data = await t.refresh_taygedo_credential(self.raw)
        self.uid = ident(data["uid"])
        self.data = data
        self.raw = json.dumps(data)

    async def roles(self):
        for attempt in range(2):
            try:
                rows, complete = await t._get_taygedo_game_roles_with_status(
                    self.data["accessToken"],
                    self.uid,
                    self.data.get("deviceId") or t._stable_device_id(self.uid),
                    proxy=None,
                )
                if not complete:
                    raise ValueError("列表不完整")
                return [
                    Role(
                        ident(row["gameId"]),
                        "default",
                        ident(row["roleId"]),
                        row["gameName"] + " · " + row["roleName"],
                    )
                    for row in rows
                ]
            except ValueError as exc:
                if not t._taygedo_reason_is_auth_failure(str(exc)):
                    raise
                if attempt or not self.data.get("refreshToken"):
                    raise AuthError from exc
                self.data = await t.refresh_taygedo_credential(self.raw)
                if ident(self.data["uid"]) != self.uid:
                    raise AuthError from None
                self.raw = json.dumps(self.data)


PROVIDERS = {"米游社": Mi, "森空岛": Skland, "库街区": Kuro, "塔吉多": Taygedo}
AUTH_ERRORS = (
    AuthError,
    m._RiskControlError,
    k._KuroAuthError,
    k._KuroRiskError,
    s.SklandAuthenticationError,
)
