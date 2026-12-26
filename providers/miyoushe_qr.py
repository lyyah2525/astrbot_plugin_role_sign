# Modified 2026-12-26 for role-only AstrBot integration; AUTO-MAS b3b79d9.
from __future__ import annotations

#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   GameToken API compatibility knowledge:
#       nonebot-plugin-mystool Copyright (c) 2022 Ljzd-PRO (MIT License)
#       https://github.com/Ljzd-PRO/nonebot-plugin-mystool
#   Passport App QR compatibility knowledge:
#       PizzaHelperUnited Copyright (c) 2024 and onwards Pizza Studio
#       https://github.com/pizza-studio/PizzaHelperUnited (AGPL-3.0-or-later)

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

#   Contact: DLmaster_361@163.com

"""
米游社签到扫码登录。App 和 Web 仅在 Passport 确认后提取签到所需字段。
二维码和登录票据只在当前进程内有效，不接受外部传入的旧版游戏登录票据。

参考项目:
  - https://github.com/thesadru/genshin.py (2026-06 最新)
  - https://github.com/Marchen-orz/MiyoQian (Passport App QR 与 Token 派生)
"""

import hashlib
import json
import random
import time
from http.cookies import CookieError, SimpleCookie
from typing import ClassVar
from urllib.parse import parse_qs, urlparse

import httpx

from . import miyoushe as m
from .transport import create_community_client, format_exception_reason, get_logger

logger = get_logger("米游社扫码登录")

# ---- Passport QR 登录 API（对齐 genshin.py） ----

CREATE_QRCODE_URL = (
    "https://passport-api.miyoushe.com/account/ma-cn-passport/web/createQRLogin"
)
CHECK_QRCODE_URL = (
    "https://passport-api.miyoushe.com/account/ma-cn-passport/web/queryQRLoginStatus"
)
# ---- Passport App QR 登录 API（替代已废弃的 Panda GameToken QR） ----
PASSPORT_APP_CREATE_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-passport/app/createQRLogin"
)
PASSPORT_APP_CHECK_URL = (
    "https://passport-api.mihoyo.com/account/ma-cn-passport/app/queryQRLoginStatus"
)
PASSPORT_APP_ID = "bll8iq97cem8"
PASSPORT_APP_CLIENT_TYPE = "3"
PASSPORT_APP_VERSION = "2.90.1"
PASSPORT_APP_USER_AGENT = "Mozilla/5.0 miHoYoBBS/2.90.1 Capture/2.2.0"
_PASSPORT_APP_TICKET_PREFIX = "passport-bbs:"
MULTI_TOKEN_URL = "https://api-takumi.mihoyo.com/auth/api/getMultiTokenByLoginTicket"

# ---- 请求头（对齐 genshin.py QRCODE_HEADERS） ----

QR_HEADERS = {
    "x-rpc-app_id": "bll8iq97cem8",
    "x-rpc-client_type": "4",
    "x-rpc-game_biz": "bbs_cn",
    "x-rpc-device_fp": "38d7fa104e5d7",
}

QR_EXPIRED_MESSAGE = "二维码已过期或无效，请重新生成"

# Passport QR 登录目前返回 v2 Cookie。签到模块仍兼容旧字段，因此在
# 保存前补充旧字段别名，同时保留服务端返回的原始字段。
_QR_COOKIE_ALIASES = {
    "cookie_token_v2": "cookie_token",
    "stoken_v2": "stoken",
    "ltuid_v2": "stuid",
    "stuid_v2": "stuid",
    "account_id_v2": "account_id",
    "mid_v2": "mid",
    "ltmid_v2": "mid",
    "account_mid_v2": "mid",
    "ltoken_v2": "ltoken",
}

_QR_COOKIE_FIELDS = (
    "uni_web_token",
    "cookie_token",
    "cookie_token_v2",
    "stoken",
    "stoken_v2",
    "mid",
    "mid_v2",
    "ltmid_v2",
    "account_mid_v2",
    "ltoken",
    "ltoken_v2",
    "stuid",
    "stuid_v2",
    "ltuid",
    "ltuid_v2",
    "account_id",
    "account_id_v2",
    "login_uid",
    # login_ticket 仅用于缺少 stoken 时换取 stoken，不参与签到请求。
    "login_ticket",
)

_QR_V2_COOKIE_PAIRS = (
    ("cookie_token", "cookie_token_v2"),
    ("stoken", "stoken_v2"),
    ("ltoken", "ltoken_v2"),
)


def _is_expired_message(message: object) -> bool:
    """判断 Passport 错误消息是否表示二维码已经失效。"""
    if not isinstance(message, str):
        return False
    message = message.lower()
    return any(
        hint in message
        for hint in (
            "expired",
            "expire",
            "invalid qr",
            "二维码已过期",
            "二维码失效",
            "二维码无效",
        )
    )


def _add_qr_cookie_aliases(cookie_parts: dict[str, str]) -> None:
    """补全签到模块使用的旧 Cookie 字段名，不覆盖服务端原值。"""
    # 部分扫码响应只使用旧字段名，但值已经是 v2 格式；补出 v2 字段，
    # 使后续便笺查询可以识别完整认证形态。
    for source, target in _QR_V2_COOKIE_PAIRS:
        value = cookie_parts.get(source)
        if not cookie_parts.get(target) and value and value.startswith("v2_"):
            cookie_parts[target] = value
    for source, target in _QR_COOKIE_ALIASES.items():
        if not cookie_parts.get(target) and cookie_parts.get(source):
            cookie_parts[target] = cookie_parts[source]


async def _supplement_stoken(
    cookie_parts: dict[str, str], proxy: str | None = None
) -> None:
    """用 login_ticket 补全缺失的 stoken，失败时保持原有字段不变。

    只有缺少签到凭据且返回一次性登录票据时才需要这一步。

    Args:
        cookie_parts: 已从扫码响应解析出的 Cookie 字段，就地补全。
        proxy: 代理地址，与扫码请求保持一致。
    """
    login_ticket = cookie_parts.get("login_ticket")
    uid = next(
        (
            cookie_parts[key]
            for key in (
                "stuid",
                "stuid_v2",
                "ltuid",
                "ltuid_v2",
                "account_id",
                "account_id_v2",
                "login_uid",
            )
            if cookie_parts.get(key)
        ),
        "",
    )
    if not login_ticket or not uid:
        return

    try:
        async with create_community_client(
            proxy=proxy or None,
        ) as client:
            resp = await client.get(
                MULTI_TOKEN_URL,
                params={
                    "login_ticket": login_ticket,
                    "token_types": "3",
                    "uid": uid,
                },
                timeout=10.0,
            )
        if m.restricted_response(resp):
            raise QRFailure("M10")
        payload = resp.json()
        if m.requires_verification(payload):
            raise QRFailure("M10")
        if not resp.is_success:
            return
    except (httpx.HTTPError, OSError, ValueError) as e:
        logger.warning(format_exception_reason(e, stage="补全 stoken 请求失败"))
        return

    if not isinstance(payload, dict) or payload.get("retcode") not in (0, "0"):
        logger.warning("补全 stoken 失败：login_ticket 可能已过期")
        return

    data = payload.get("data")
    token_list = data.get("list") if isinstance(data, dict) else None
    if not isinstance(token_list, list):
        return
    for token_info in token_list:
        if not isinstance(token_info, dict):
            continue
        name = token_info.get("name")
        token = token_info.get("token")
        if not isinstance(token, str) or not token:
            continue
        if name in ("stoken", "stoken_v2"):
            _put(cookie_parts, name, token)
            if name == "stoken_v2" or token.startswith("v2_"):
                # v2 stoken 必须配套 mid，否则保存校验会直接拒绝。
                _put(cookie_parts, "stoken_v2", token)
                _put(cookie_parts, "mid", token_info.get("mid"))
        elif name in ("ltoken", "ltoken_v2"):
            _put(cookie_parts, name, token)
    # 上游可能返回空列表，只有确实补到 stoken 才记成功，避免误导排查。
    if cookie_parts.get("stoken_v2"):
        logger.info("已通过 login_ticket 补全 stoken_v2")
    elif cookie_parts.get("stoken"):
        logger.warning("login_ticket 仅返回 stoken_v1，未补全 stoken_v2")
    else:
        logger.warning("补全 stoken 未获得可用 Token")


_UID_KEYS = (
    "stuid",
    "stuid_v2",
    "ltuid",
    "ltuid_v2",
    "account_id",
    "account_id_v2",
    "login_uid",
)
_MID_KEYS = ("mid", "mid_v2", "ltmid_v2", "account_mid_v2")


class QRFailure(Exception):
    # No upstream messages, request URLs, identifiers or credentials in diagnostics.
    reasons: ClassVar[dict[str, str]] = {
        "M01": "二维码已过期，请重新发起绑定或重登。",
        "M02": "本次扫码已取消。",
        "M03": "无法连接米游社扫码服务，请检查部署机网络。",
        "M04": "米游社未接受扫码查询，请在官方 App 查看登录提示。",
        "M05": "扫码服务返回了无法识别的状态或数据格式。",
        "M06": "扫码已确认，但未返回有效的账号标识。",
        "M07": "扫码已确认，但没有取得可用于签到的登录凭据。",
        "M08": "登录信息不一致，已停止绑定，请核对 App 当前账号。",
        "M09-N": "换取签到凭据时网络连接失败，请检查部署机网络。",
        "M09-S": "换取签到凭据时请求超时，请稍后重新扫码。",
        "M09-H": "换取签到凭据时服务返回 HTTP 错误。",
        "M09-J": "换取签到凭据时返回的数据格式异常。",
        "M09-R": "米游社未接受本次凭据换取，请检查 App 登录状态。",
        "M09-T": "换取结果中没有唯一有效的签到凭据。",
        "M10": "米游社要求额外验证或限制了请求，请先在官方 App 处理。",
        "M11": "扫码已确认，但米游社角色接口未接受本次登录，未保存。",
        "M12": "扫码已确认，但无法读取角色列表，未保存。请检查网络后再试。",
    }

    def __init__(self, code, exchange=None):
        self.code = code if code in self.reasons else "M05"
        self.diagnostic = self.code
        if exchange and self.code.startswith("M09-"):
            self.diagnostic += " / " + exchange.route
            if exchange.number is not None:
                self.diagnostic += f" / {exchange.number}"
        super().__init__(self.diagnostic)


def _serialize_cookie_parts(cookie_parts: dict[str, str]) -> str:
    """完整序列化 Cookie 字段，不裁剪字段和值。"""

    return "; ".join(f"{key}={value}" for key, value in cookie_parts.items() if value)


def _qr_headers(device: str) -> dict:
    """构建带 device_id 的请求头"""
    headers = QR_HEADERS.copy()
    headers["x-rpc-device_id"] = device
    return headers


def _passport_app_qr_headers(
    device: str,
    *,
    body: str = "{}",
    app_id: str = PASSPORT_APP_ID,
) -> dict[str, str]:
    """构建与扫码所属应用一致的 Passport 请求头。"""

    headers = {
        "x-rpc-app_id": app_id,
        "x-rpc-client_type": PASSPORT_APP_CLIENT_TYPE,
        "x-rpc-device_id": device,
        "User-Agent": PASSPORT_APP_USER_AGENT,
        "Content-Type": "application/json",
    }
    # MiyoQian 的米游社 App QR 使用 4X 签名；签名正文与实际发送字节一致。
    timestamp = str(int(time.time()))
    nonce = str(random.randint(100000, 200000))
    digest = hashlib.md5(
        (
            f"salt=xV8v4Qu54lUKrEYFZkJhB8cuOh9Asafs&t={timestamp}&r={nonce}&b={body}&q="
        ).encode()
    ).hexdigest()
    headers.update(
        {
            "x-rpc-app_version": PASSPORT_APP_VERSION,
            "x-rpc-sdk_version": PASSPORT_APP_VERSION,
            "x-rpc-account_version": PASSPORT_APP_VERSION,
            "x-rpc-game_biz": "bbs_cn",
            "DS": f"{timestamp},{nonce},{digest}",
        }
    )
    return headers


async def _complete_signin(parts, device, proxy):
    _add_qr_cookie_aliases(parts)
    ids = {parts[key] for key in _UID_KEYS if parts.get(key)}
    if not ids:
        raise QRFailure("M06")
    if len(ids) != 1 or len({parts[key] for key in _MID_KEYS if parts.get(key)}) > 1:
        raise QRFailure("M08")
    uid = ids.pop()
    if (
        not uid.isascii()
        or not uid.isdigit()
        or not 0 < len(uid) <= 96
        or int(uid) == 0
    ):
        raise QRFailure("M06")
    # A CookieToken is sufficient for role discovery and attendance; the original
    # widget/notes requirement for an additional stoken_v2 + mid does not apply.
    if not parts.get("cookie_token") and not (parts.get("stoken") and parts.get("mid")):
        await _supplement_stoken(parts, proxy)
        _add_qr_cookie_aliases(parts)
    parts.pop("login_ticket", None)
    if not parts.get("cookie_token"):
        stoken = parts.get("stoken_v2") or parts.get("stoken")
        mid = parts.get("mid")
        if not stoken or not mid:
            raise QRFailure("M07")
        try:
            parts["cookie_token"] = await m.derive_miyoushe_cookie_token(
                stoken, mid, uid, proxy, device=device, v2=bool(parts.get("stoken_v2"))
            )
        except m.ExchangeError as exc:
            raise QRFailure(exc.code, exc) from None
        if parts.get("stoken_v2"):
            parts["cookie_token_v2"] = parts["cookie_token"]
        _add_qr_cookie_aliases(parts)
    if parts.get("cookie_token_v2"):
        # A v2 alias must never be overwritten with a different legacy token.
        parts["cookie_token"] = parts["cookie_token_v2"]
        m.with_v2_aliases(parts, uid)
    return {"status": "Confirmed", "cookies_str": _serialize_cookie_parts(parts)}


def _passport_app_qr_data(payload: object) -> tuple[str, str] | None:
    """从 Passport App 创建响应中提取可信二维码 URL 和 ticket。"""

    if not isinstance(payload, dict):
        return None
    qr_url = str(payload.get("url") or "").strip()
    parsed = urlparse(qr_url)
    if (
        parsed.scheme.lower() != "https"
        or parsed.netloc.lower() != "user.mihoyo.com"
        or parsed.path.lower() != "/login-platform/mobile.html"
    ):
        return None
    ticket = str(payload.get("ticket") or "").strip()
    if not ticket:
        ticket_values = parse_qs(parsed.query).get("tk", [])
        ticket = str(ticket_values[0] if ticket_values else "").strip()
    if not ticket:
        return None
    return qr_url, ticket


async def _create_passport_app_qr(
    device: str, proxy: str | None = None
) -> tuple[str, str] | None:
    """创建新版 Passport App 扫码二维码。"""

    async with create_community_client(
        proxy=proxy or None,
    ) as client:
        response = await client.post(
            PASSPORT_APP_CREATE_URL,
            headers=_passport_app_qr_headers(device),
            content="{}",
            timeout=15.0,
        )
        if m.restricted_response(response):
            raise QRFailure("M10")
        payload = response.json()
        if m.requires_verification(payload):
            raise QRFailure("M10")
        if not response.is_success:
            return None
    if not isinstance(payload, dict) or payload.get("retcode") not in (0, "0"):
        return None
    return _passport_app_qr_data(payload.get("data"))


async def create_qr_login(proxy: str | None = None) -> dict:
    """创建米游社扫码登录二维码（Passport App 优先）

    优先使用可直接返回 stoken 的 Passport App 链路；其不可用时继续使用
    原 Passport Web 兼容链路。

    Returns:
        {ticket, qr_url, device} 或 {error}
    """
    from uuid import uuid4

    device = str(uuid4()).upper()

    try:
        passport_app_qr = await _create_passport_app_qr(device, proxy)
    except (httpx.HTTPError, OSError, ValueError) as error:
        logger.debug(f"Passport App QR 不可用，回退 Web: {type(error).__name__}")
        passport_app_qr = None
    except (KeyError, TypeError) as error:
        logger.debug(f"Passport App QR 回退 Web: {type(error).__name__}")
        passport_app_qr = None

    if passport_app_qr is not None:
        qr_url, passport_app_ticket = passport_app_qr
        logger.info("Passport App QR 创建成功")
        return {
            "ticket": (f"{_PASSPORT_APP_TICKET_PREFIX}{passport_app_ticket}"),
            "qr_url": qr_url,
            "device": device,
        }

    try:
        headers = _qr_headers(device)
        async with create_community_client(proxy=proxy or None) as client:
            resp = await client.post(
                CREATE_QRCODE_URL,
                headers=headers,
                timeout=30.0,
            )
            if m.restricted_response(resp):
                raise QRFailure("M10")
            data = resp.json()
            if m.requires_verification(data):
                raise QRFailure("M10")
            if not resp.is_success:
                raise QRFailure("M04")
        if not isinstance(data, dict):
            logger.error("创建二维码响应格式无效")
            return {"error": "服务器返回空响应，无法创建二维码"}

        qr_data = data.get("data")
        data_keys = sorted(qr_data) if isinstance(qr_data, dict) else []
        logger.debug(
            f"QR create 响应: retcode={data.get('retcode')}, data_keys={data_keys}"
        )

        if data.get("retcode") not in (0, "0"):
            message = data.get("message")
            return {
                "error": message
                if isinstance(message, str) and message
                else "创建二维码失败"
            }

        if not isinstance(qr_data, dict):
            logger.error("创建二维码数据格式无效")
            return {"error": "服务器返回空响应，无法创建二维码"}
        qr_url = qr_data.get("url", "")
        ticket = qr_data.get("ticket", "")

        if not qr_url or not ticket:
            logger.error("创建二维码响应缺少必要字段")
            return {"error": "返回数据缺少二维码 url 或 ticket"}

        logger.info("QR 创建成功")
        return {"ticket": ticket, "qr_url": qr_url, "device": device}
    except (httpx.HTTPError, OSError) as e:
        logger.warning(format_exception_reason(e, stage="创建扫码登录网络请求失败"))
        return {"error": "创建二维码网络请求失败，请检查网络或代理设置"}
    except ValueError:
        logger.exception("创建扫码登录响应解析异常")
        return {"error": "二维码响应解析失败"}
    except QRFailure:
        raise
    except Exception:
        logger.exception("创建扫码登录程序异常")
        return {"error": "创建二维码失败，请稍后重试"}


async def check_qr_status(ticket: str, device: str, proxy: str | None = None) -> dict:
    """Query only the Passport endpoint that issued this in-memory ticket."""
    app = ticket.startswith(_PASSPORT_APP_TICKET_PREFIX)
    if app:
        body = json.dumps(
            {"ticket": ticket.removeprefix(_PASSPORT_APP_TICKET_PREFIX)},
            separators=(",", ":"),
        )
        url = PASSPORT_APP_CHECK_URL
        request = {
            "headers": _passport_app_qr_headers(device, body=body),
            "content": body,
        }
    else:
        url = CHECK_QRCODE_URL
        request = {"headers": _qr_headers(device), "json": {"ticket": ticket}}
    try:
        async with create_community_client(proxy=proxy or None) as client:
            response = await client.post(url, timeout=30.0, **request)
        if m.restricted_response(response):
            raise QRFailure("M10")
        if not response.is_success:
            raise QRFailure("M04")
        data = response.json()
    except (httpx.HTTPError, OSError):
        raise QRFailure("M03") from None
    except ValueError:
        raise QRFailure("M05") from None
    if not isinstance(data, dict):
        raise QRFailure("M05")
    if m.requires_verification(data):
        raise QRFailure("M10")
    code = data.get("retcode")
    if code in (-106, "-106") or (
        code not in (0, "0") and _is_expired_message(data.get("message"))
    ):
        raise QRFailure("M01")
    if code not in (0, "0") or isinstance(code, bool):
        raise QRFailure("M04")
    payload = data.get("data")
    if not isinstance(payload, dict):
        raise QRFailure("M05")
    status = payload.get("status")
    if status in ("Created", "Init"):
        return {"status": "Init"}
    if status == "Scanned":
        return {"status": "Scanned"}
    if status == "Expired":
        raise QRFailure("M01")
    if status in ("Canceled", "Cancelled"):
        raise QRFailure("M02")
    if status != "Confirmed":
        raise QRFailure("M05")
    parts = _extract_cookies_from_headers(response, payload)
    return await _complete_signin(parts, device, proxy)


def _put(parts, key, value):
    if key not in _QR_COOKIE_FIELDS or value in ("", None):
        return
    if key in _UID_KEYS and type(value) is int:
        value = str(value)
    if not isinstance(value, str) or any(ch in value for ch in ";\r\n"):
        raise QRFailure("M05")
    value = value.strip()
    if not value:
        return
    if key in parts and parts[key] != value:
        raise QRFailure("M08")
    parts[key] = value


def _extract_cookie_payload(parts, payload, depth=0):
    if not isinstance(payload, dict):
        return
    for key in _QR_COOKIE_FIELDS:
        _put(parts, key, payload.get(key))
    for key in ("aid", "uid"):
        _put(parts, "account_id_v2", payload.get(key))
    info = payload.get("user_info")
    if isinstance(info, dict):
        for key in ("aid", "uid", "account_id"):
            _put(parts, "account_id_v2", info.get(key))
        _put(parts, "mid", info.get("mid"))
    tokens = payload.get("tokens")
    if isinstance(tokens, dict):
        for key, value in tokens.items():
            _put(parts, key, value)
    elif isinstance(tokens, list):
        for entry in tokens:
            if not isinstance(entry, dict):
                continue
            key = entry.get("name")
            kind = str(entry.get("token_type"))
            if "token_type" in entry:
                typed = {"1": "stoken_v2", "4": "cookie_token_v2"}.get(kind)
                if not typed:
                    continue
                if key in _QR_COOKIE_FIELDS and key not in (
                    typed,
                    typed.removesuffix("_v2"),
                ):
                    raise QRFailure("M05")
                key = typed
            _put(parts, key, entry.get("token"))
    for key in ("cookie", "cookies", "cookie_str", "cookies_str"):
        raw = payload.get(key)
        if isinstance(raw, str):
            for pair in raw.split(";"):
                field, sep, value = pair.partition("=")
                if sep:
                    _put(parts, field.strip(), value)
        elif isinstance(raw, dict):
            for field, value in raw.items():
                _put(parts, field, value)
    if depth < 2:
        for key in ("data", "result", "payload", "login_data"):
            nested = payload.get(key)
            if isinstance(nested, str):
                try:
                    nested = json.loads(nested)
                except ValueError:
                    continue
            if isinstance(nested, dict):
                _extract_cookie_payload(parts, nested, depth + 1)


def _extract_cookies_from_headers(response, payload):
    parts = {}
    for header in response.headers.get_list("set-cookie"):
        cookie = SimpleCookie()
        try:
            cookie.load(header)
        except CookieError:
            continue
        for key, morsel in cookie.items():
            _put(parts, key, morsel.value)
    for cookie in response.cookies.jar:
        _put(parts, cookie.name, cookie.value)
    _extract_cookie_payload(parts, payload)
    return parts
