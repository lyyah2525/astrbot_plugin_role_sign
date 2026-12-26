# Modified 2026-12-26 for role-only AstrBot integration; AUTO-MAS b3b79d9.
from __future__ import annotations

#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025-2026 AUTO-MAS Team
#   This file incorporates work covered by the following copyright and
#   permission notice:
#
#       nonebot-plugin-mystool Copyright © 2023-2025 Ljzd-PRO
#       https://github.com/Ljzd-PRO/nonebot-plugin-mystool
#
#       MYS_Game_Singin Copyright © 2023 GildedFlames
#       https://github.com/GildedFlames/MYS_Game_Singin
#
#       MihoyoBBSTools Copyright (c) 2021-2022 Womsxd (MIT License)
#       https://github.com/Womsxd/MihoyoBBSTools
#
#       A-game_checkin Copyright (c) 2025 yoshino-xiao7 (MIT License)
#       https://github.com/yoshino-xiao7/A-game_checkin
#   This file is part of AUTO-MAS.
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.
#   Contact: DLmaster_361@163.com
import hashlib
import json
import random
import secrets
import string
import time
import uuid
from dataclasses import dataclass, field

import httpx

from .transport import create_community_client, format_exception_reason, get_logger

logger = get_logger("米游社签到任务")


# ==================== 常量 ====================

# 签到 API（对齐参考项目域名）
ROLES_URL = "https://api-takumi.mihoyo.com/binding/api/getUserGameRolesByCookie"
SIGN_URL = "https://api-takumi.mihoyo.com/event/luna/sign"
ZZZ_SIGN_URL = "https://act-nap-api.mihoyo.com/event/luna/zzz/sign"
ZZZ_INFO_URL = "https://act-nap-api.mihoyo.com/event/luna/zzz/info"
HOME_URL = "https://api-takumi.mihoyo.com/event/luna/home"
INFO_URL = "https://api-takumi.mihoyo.com/event/luna/info"

# Passport Token 派生 API（对齐 MihoyoBBSTools 域名）
PASSPORT_COOKIE_URL = (
    "https://api-takumi.mihoyo.com/auth/api/getCookieAccountInfoBySToken"
)

# DS 签名 Salt（对齐 MihoyoBBSTools）
SALT_WEB = "DlOUwIupfU6YespEUWDJmXtutuXV6owG"  # web 端 salt（游戏社区 GET 请求）
SALT_DATA = "t0qEgfub6cvueAPgR5m9aQWWVciEer7v"  # 有 body/query 的请求（x6）

# 验证码重试配置


@dataclass(frozen=True)
class MiyousheSessionCapabilities:
    """米游社会话的脱敏能力状态，不包含任何凭据值。"""

    has_uid: bool
    has_cookie_token: bool
    has_stoken: bool
    has_stoken_v2: bool
    has_mid: bool

    @property
    def activity_missing_fields(self) -> tuple[str, ...]:
        """返回实时便笺缺失的必要凭据字段名。"""

        missing = []
        if not self.has_stoken_v2:
            missing.append("stoken_v2")
        if not self.has_mid:
            missing.append("mid")
        return tuple(missing)

    @property
    def activity_ready(self) -> bool:
        """是否具备实时便笺所需的 v2 stoken 能力。"""

        return self.has_uid and not self.activity_missing_fields

    @property
    def activity_reason(self) -> str:
        """返回可展示但不含凭据值的受限原因。"""

        missing = self.activity_missing_fields
        if not self.has_uid:
            return "米游社凭据缺少 UID 字段"
        if not missing:
            return ""
        return f"米游社实时便笺需要完整的 {' 和 '.join(missing)}，当前凭据能力受限"


@dataclass(frozen=True)
class MiyousheSession:
    """一次米游社运行使用的内存会话。"""

    cookies: dict[str, str] = field(repr=False)
    uid: str
    device_id: str = field(repr=False)
    capabilities: MiyousheSessionCapabilities


GAME_CONFIG = {
    "hk4e_cn": {
        "name": "原神",
        "act_id": "e202311201442471",
        "sign_url": SIGN_URL,
        "signgame": "hk4e",
        "extra_headers": {
            "x-rpc-signgame": "hk4e",
            "Origin": "https://act.mihoyo.com",
            "Referer": "https://act.mihoyo.com/",
        },
    },
    "hkrpg_cn": {
        "name": "星穹铁道",
        "act_id": "e202304121516551",
        "sign_url": SIGN_URL,
        "signgame": "",
        "extra_headers": {
            "Origin": "https://act.mihoyo.com",
            "Referer": "https://act.mihoyo.com/",
        },
    },
    "nap_cn": {
        "name": "绝区零",
        "act_id": "e202406242138391",
        "sign_url": ZZZ_SIGN_URL,
        "info_url": ZZZ_INFO_URL,
        "signgame": "zzz",
        "extra_headers": {
            "x-rpc-signgame": "zzz",
            "Origin": "https://act.mihoyo.com",
            "Referer": "https://act.mihoyo.com/",
            "Host": "act-nap-api.mihoyo.com",
        },
    },
    "bh2_cn": {
        "name": "崩坏学园2",
        "act_id": "e202203291431091",
        "sign_url": SIGN_URL,
        "signgame": "",
        "extra_headers": {
            "Origin": "https://act.mihoyo.com",
            "Referer": "https://act.mihoyo.com/",
        },
    },
    "bh3_cn": {
        "name": "崩坏3",
        "act_id": "e202306201626331",
        "sign_url": SIGN_URL,
        "signgame": "",
        "extra_headers": {
            "Origin": "https://act.mihoyo.com",
            "Referer": "https://act.mihoyo.com/",
        },
    },
    "nxx_cn": {
        "name": "未定事件簿",
        "act_id": "e202202251749321",
        "sign_url": SIGN_URL,
        "signgame": "",
        "extra_headers": {
            "Origin": "https://act.mihoyo.com",
            "Referer": "https://act.mihoyo.com/",
        },
    },
}

# 通用请求头（对齐 MihoyoBBSTools 游戏社区 headers）
BASE_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://webstatic.mihoyo.com",
    "x-rpc-app_version": "2.99.1",
    "User-Agent": "Mozilla/5.0 (Linux; Android 12; Unspecified Device) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Version/4.0 Chrome/103.0.5060.129 Mobile Safari/537.36 "
    "miHoYoBBS/2.99.1",
    "x-rpc-client_type": "5",
    "Referer": "https://act.mihoyo.com/",
    "Accept-Encoding": "gzip, deflate",
    "Accept-Language": "zh-CN,en-US;q=0.8",
    "X-Requested-With": "com.mihoyo.hyperion",
    "x-rpc-channel": "miyousheluodi",
    "Connection": "keep-alive",
    "Content-Type": "application/json;charset=utf-8",
}


# ==================== 工具函数 ====================


class _RiskControlError(Exception):
    """风控异常：API 返回空响应或非 JSON 内容"""


def _log_miyoushe_exception(stage: str, error: Exception) -> str:
    """按异常类型记录米游社失败，并返回安全的非空原因。"""

    expected = isinstance(
        error,
        (
            _RiskControlError,
            ValueError,
            httpx.HTTPError,
            TimeoutError,
            ConnectionError,
        ),
    )
    reason = format_exception_reason(
        error,
        stage=stage,
        include_message=expected,
    )
    if expected:
        logger.warning(reason)
    else:
        logger.exception(f"{stage}程序异常")
    return reason


def _safe_json_parse(response: httpx.Response) -> dict[str, object]:
    """安全解析 API 响应 JSON

    当响应为空或非 JSON 时（通常是风控拦截），抛出 _RiskControlError。

    Args:
        response: httpx 响应对象

    Returns:
        解析后的 JSON 字典

    Raises:
        _RiskControlError: 响应为空或非 JSON（疑似风控）
    """
    text = response.text.strip()
    if not text:
        raise _RiskControlError("API 返回空响应，疑似被风控")
    try:
        data = response.json()
    except ValueError as exc:
        raise _RiskControlError(
            f"API 返回非 JSON 内容，疑似被风控: {text[:100]}"
        ) from exc
    if not isinstance(data, dict):
        raise _RiskControlError("API 返回异常 JSON 格式，疑似被风控")
    return data


def _parse_cookie(cookie_str: str) -> dict[str, str]:
    """解析 cookie 字符串为字典"""
    cookies: dict[str, str] = {}
    for item in cookie_str.split(";"):
        item = item.strip()
        if "=" in item:
            key, value = item.split("=", 1)
            cookies[key.strip()] = value.strip()
    return cookies


def _build_cookie_str(cookies: dict[str, str]) -> str:
    """将 cookie 字典序列化为字符串"""
    return "; ".join(f"{k}={v}" for k, v in cookies.items())


def merge_miyoushe_cookie_update(cookie: str, updated_cookie: str) -> str:
    """合并刷新结果，避免新增 Cookie 字段时丢失原始认证字段。"""
    current = _parse_cookie(cookie)
    refreshed = _parse_cookie(updated_cookie)
    if not refreshed:
        return cookie
    if not current:
        return updated_cookie

    merged = current.copy()
    for key, value in refreshed.items():
        if value:
            merged[key] = value
    return _build_cookie_str(merged)


def _generate_ds(body: str = "", query: str = "") -> str:
    """生成 DS (Dynamic Secret) 签名

    对齐 MihoyoBBSTools：游戏社区 GET 请求使用 SALT_WEB，
    POST 请求（有 body）使用 SALT_DATA。

    Args:
        body: 请求体 JSON 字符串
        query: URL 查询参数字符串

    Returns:
        DS 签名字符串，格式 "t,r,md5hash"
    """
    t = str(int(time.time()))
    r = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))

    if body or query:
        salt = SALT_DATA
        raw = f"salt={salt}&t={t}&r={r}&b={body}&q={query}"
    else:
        salt = SALT_WEB
        raw = f"salt={salt}&t={t}&r={r}"

    md5_hash = hashlib.md5(raw.encode()).hexdigest()
    return f"{t},{r},{md5_hash}"


def _generate_device_id(cookie: str) -> str:
    """生成确定性 device_id

    优先以 cookie 中的米游社 UID（stuid 等）为种子，保证同一账号在
    token 刷新（cookie 串变化）后设备指纹保持稳定，避免触发风控；
    无法提取 UID 时退回以整个 cookie 串为种子。
    与 MihoyoBBSTools 的设备指纹策略一致。

    Args:
        cookie: cookie 字符串

    Returns:
        UUID 字符串
    """
    seed = _get_stuid(_parse_cookie(cookie)) or cookie
    return str(uuid.uuid3(uuid.NAMESPACE_URL, seed))


def _get_stuid(cookies: dict[str, str]) -> str:
    """从 cookie 中提取米游社 UID

    按优先级依次检查：stuid, stuid_v2, ltuid, account_id, login_uid,
    ltuid_v2, account_id_v2
    """
    for key in (
        "stuid",
        "stuid_v2",
        "ltuid",
        "account_id",
        "login_uid",
        "ltuid_v2",
        "account_id_v2",
    ):
        if cookies.get(key):
            return cookies[key]
    return ""


def _ensure_uid_aliases(cookies: dict[str, str], uid: str) -> None:
    """补全所有 UID 别名字段，确保 API 能识别

    米游社 API 可能检查 ltuid、account_id 等特定字段名，
    统一注入所有别名以最大程度兼容。
    """
    for key in ("stuid", "ltuid", "account_id", "login_uid"):
        if key not in cookies or not cookies[key]:
            cookies[key] = uid


def _ensure_auth_aliases(cookies: dict[str, str]) -> None:
    """将 Passport v2 认证字段补齐为签到接口兼容的旧字段名。"""
    aliases = {
        "cookie_token_v2": "cookie_token",
        "stoken_v2": "stoken",
        "mid_v2": "mid",
        "ltmid_v2": "mid",
        "account_mid_v2": "mid",
    }
    for source, target in aliases.items():
        if not cookies.get(target) and cookies.get(source):
            cookies[target] = cookies[source]


def prepare_miyoushe_session(cookie: str) -> MiyousheSession:
    """统一解析米游社 Cookie、认证别名、设备 ID 和脱敏能力。"""

    cookies = _parse_cookie(cookie)
    _ensure_auth_aliases(cookies)
    uid = _get_stuid(cookies)
    stoken = str(cookies.get("stoken") or "").strip()
    stoken_v2 = str(cookies.get("stoken_v2") or "").strip()
    capabilities = MiyousheSessionCapabilities(
        has_uid=bool(uid),
        has_cookie_token=bool(cookies.get("cookie_token")),
        has_stoken=bool(stoken),
        has_stoken_v2=bool(stoken_v2 or stoken.startswith("v2_")),
        has_mid=bool(cookies.get("mid")),
    )
    return MiyousheSession(
        cookies=cookies,
        uid=uid,
        device_id=_generate_device_id(cookie),
        capabilities=capabilities,
    )


def validate_miyoushe_cookie(cookie: str) -> None:
    """校验米游社凭据包含签到所需的 UID 和认证字段。"""

    session = prepare_miyoushe_session(cookie)
    if not session.capabilities.has_uid:
        raise ValueError("Cookie 缺少 UID 字段")
    if session.capabilities.has_cookie_token:
        return
    if session.capabilities.has_stoken and session.capabilities.has_mid:
        return
    if session.capabilities.has_stoken:
        raise ValueError("stoken Cookie 缺少 mid 字段")
    raise ValueError("Cookie 缺少认证字段 (cookie_token 或 stoken)")


# ==================== Token 派生 ====================


PASSPORT_EXCHANGE_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-session/app/exchange"
)
_PASSPORT_LIFECYCLE = str(uuid.uuid4())


class ExchangeError(Exception):
    """Only locally generated classifications cross the chat boundary."""

    def __init__(self, code, route, number=None):
        self.code = code
        self.route = "V2" if route == "V2" else "V1"
        self.number = (
            number if type(number) is int and -999999 <= number <= 999999 else None
        )
        super().__init__(code)


def _exchange_headers(body, device):
    # Passport's exchange contract uses a different DS profile from QR polling.
    timestamp = str(int(time.time()))
    nonce = "".join(
        secrets.choice(string.ascii_lowercase + string.digits) for _ in range(6)
    )
    material = (
        f"salt=JwYDpKvLj6MrMqqYU6jTKF17KNO2PXoS&t={timestamp}&r={nonce}&b={body}&q="
    )
    digest = hashlib.md5(material.encode()).hexdigest()
    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "DS": f"{timestamp},{nonce},{digest}",
        "x-rpc-app_id": "bll8iq97cem8",
        "x-rpc-client_type": "2",
        "x-rpc-app_version": "2.117.0",
        "x-rpc-sdk_version": "2.44.0",
        "x-rpc-account_version": "2.44.0",
        "x-rpc-game_biz": "bbs_cn",
        "x-rpc-lifecycle_id": _PASSPORT_LIFECYCLE,
        "x-rpc-device_id": device,
        "User-Agent": "okhttp/4.9.3",
    }


def restricted_response(response):
    return response.status_code in (403, 429) or bool(
        response.headers.get("x-rpc-aigis")
    )


def requires_verification(payload):
    if not isinstance(payload, dict):
        return False
    if payload.get("retcode") in (1034, "1034", -3101, "-3101"):
        return True
    return any(
        isinstance(obj, dict)
        and (
            obj.get("gt")
            or obj.get("challenge")
            or obj.get("risk_code") not in (None, 0, "0", "")
        )
        for obj in (payload, payload.get("data"))
    )


def _exchange_result(response, uid, mid, route):
    if restricted_response(response):
        raise ExchangeError("M10", route)
    if not response.is_success:
        raise ExchangeError("M09-H", route, response.status_code)
    try:
        payload = response.json()
    except ValueError:
        raise ExchangeError("M09-J", route) from None
    if not isinstance(payload, dict):
        raise ExchangeError("M09-J", route)
    code = payload.get("retcode")
    if (
        isinstance(code, str)
        and len(code) <= 7
        and code.removeprefix("-").isascii()
        and code.removeprefix("-").isdigit()
    ):
        code = int(code)
    data = payload.get("data")
    if requires_verification(payload):
        raise ExchangeError("M10", route)
    if type(code) is not int:
        raise ExchangeError("M09-J", route)
    if code != 0:
        raise ExchangeError("M09-R", route, code)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ExchangeError("M09-J", route)
    nested = data.get("token")
    if nested is None:
        nested = {}
    if not isinstance(nested, dict):
        raise ExchangeError("M09-T", route)
    if any(
        "token_type" in obj and str(obj["token_type"]) != "4" for obj in (data, nested)
    ):
        raise ExchangeError("M09-T", route)
    # An exchange does not always echo UID. Keep the UID verified by the QR
    # confirmation; reject ANY returned identity inconsistent with that session.
    objects = [payload, data, nested]
    for obj in (payload, data, nested):
        if obj.get("user_info") is not None:
            if not isinstance(obj["user_info"], dict):
                raise ExchangeError("M09-J", route)
            objects.append(obj["user_info"])
    objects.extend({c.name: c.value} for c in response.cookies.jar if c.value)
    for obj in objects:
        for key in (
            "uid",
            "aid",
            "stuid",
            "stuid_v2",
            "account_id",
            "account_id_v2",
            "ltuid",
            "ltuid_v2",
            "login_uid",
        ):
            if key in obj and str(obj[key]) != uid:
                raise ExchangeError("M08", route)
        for key in ("mid", "mid_v2", "ltmid_v2", "account_mid_v2"):
            if key in obj and obj[key] != mid:
                raise ExchangeError("M08", route)
    values = [nested.get("token")]
    values.extend(
        obj.get(key)
        for obj in objects[1:]
        for key in ("cookie_token_v2", "cookie_token")
    )
    tokens = set()
    for value in values:
        if value is None or value == "":
            continue
        if (
            not isinstance(value, str)
            or not value.isascii()
            or not value.isprintable()
            or ";" in value
            or " " in value
        ):
            raise ExchangeError("M09-T", route)
        tokens.add(value)
    if len(tokens) != 1:
        raise ExchangeError("M09-T", route)
    return tokens.pop()


async def derive_miyoushe_cookie_token(
    stoken, mid, stuid, proxy=None, *, device=None, v2=False
):
    """Select a single protocol for this authorized session. Do not retry a refusal."""
    device = device or _generate_device_id("stuid=" + stuid)
    route = "V2" if v2 or stoken.startswith("v2_") else "V1"
    try:
        async with create_community_client(proxy=proxy) as client:
            if route == "V2":
                body = json.dumps(
                    {
                        "dst_token_type": 4,
                        "src_token": {"token": stoken, "token_type": 1},
                        "mid": mid,
                    },
                    separators=(",", ":"),
                )
                response = await client.post(
                    PASSPORT_EXCHANGE_URL,
                    content=body,
                    headers=_exchange_headers(body, device),
                    timeout=30.0,
                )
            else:
                client.cookies.update({"stoken": stoken, "mid": mid, "stuid": stuid})
                response = await client.get(
                    PASSPORT_COOKIE_URL,
                    headers={**BASE_HEADERS, "x-rpc-device_id": device},
                    timeout=30.0,
                )
    except httpx.TimeoutException:
        raise ExchangeError("M09-S", route) from None
    except (httpx.HTTPError, OSError):
        raise ExchangeError("M09-N", route) from None
    return _exchange_result(response, stuid, mid, route)


def with_v2_aliases(cookies, uid):
    cookies.setdefault("account_id_v2", uid)
    cookies.setdefault("ltuid_v2", uid)
    if cookies.get("mid"):
        cookies.setdefault("account_mid_v2", cookies["mid"])
        cookies.setdefault("ltmid_v2", cookies["mid"])
    cookies["cookie_token_v2"] = cookies["cookie_token"]


# ==================== 签到主流程 ====================


def _parse_miyoushe_sign_day(value: object) -> int:
    """把签到信息中的连续签到天数转成非负整数，无法解析时返回 0。"""

    try:
        parsed = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)


async def _fetch_miyoushe_sign_info(
    cookie: str,
    game_cfg: dict[str, object],
    region: str,
    uid: str,
    *,
    proxy: str | None = None,
    device_id: str = "",
) -> dict[str, object] | None:
    """获取米游社签到信息；业务失败返回 None，网络异常仍上抛。"""

    headers = BASE_HEADERS.copy()
    query = f"lang=zh-cn&act_id={game_cfg['act_id']}&region={region}&uid={uid}"
    headers["DS"] = _generate_ds(query=query)
    headers["x-rpc-device_id"] = device_id or _generate_device_id(cookie)
    headers.update(game_cfg.get("extra_headers", {}))

    url = f"{game_cfg.get('info_url', INFO_URL)}?{query}"

    async with create_community_client(
        proxy=proxy, cookies=_parse_cookie(cookie)
    ) as client:
        response = await client.get(
            url,
            headers=headers,
            timeout=30.0,
        )
        rsp = _safe_json_parse(response)

    if rsp.get("retcode") in (-100, 1034) or (rsp.get("data") or {}).get("challenge"):
        raise _RiskControlError("需重新授权或人工验证")
    if rsp.get("retcode") != 0:
        return None

    sign_info = rsp.get("data")
    if not isinstance(sign_info, dict):
        return None
    return sign_info


async def _fetch_miyoushe_sign_reward(
    cookie: str,
    game_cfg: dict[str, object],
    sign_day: int,
    *,
    proxy: str | None = None,
    device_id: str = "",
) -> str:
    """按连续签到天数从 home 奖励列表解析今日奖励。"""

    if sign_day < 1:
        return ""

    query = f"lang=zh-cn&act_id={game_cfg['act_id']}"
    headers = BASE_HEADERS.copy()
    headers["DS"] = _generate_ds(query=query)
    headers["x-rpc-device_id"] = device_id or _generate_device_id(cookie)
    headers.update(game_cfg.get("extra_headers", {}))

    info_url = str(game_cfg.get("info_url", INFO_URL))
    base_url = info_url.rsplit("/", 1)[0] if info_url.endswith("/info") else None
    url = f"{base_url or HOME_URL}/home?{query}"

    try:
        async with create_community_client(
            proxy=proxy, cookies=_parse_cookie(cookie)
        ) as client:
            response = await client.get(
                url,
                headers=headers,
                timeout=30.0,
            )
            rsp = _safe_json_parse(response)
    except (httpx.HTTPError, ValueError, _RiskControlError) as e:
        logger.debug(f"获取{game_cfg['name']}签到奖励失败: {e}")
        return ""

    if rsp.get("retcode") != 0:
        return ""

    data = rsp.get("data")
    if not isinstance(data, dict):
        return ""

    awards = data.get("awards") or []
    if not isinstance(awards, list) or sign_day > len(awards):
        return ""

    award = awards[sign_day - 1]
    if not isinstance(award, dict):
        return ""

    name = award.get("name") or ""
    count = award.get("cnt", 1)
    if not name:
        return ""
    return f"{name}x{count}"
