# Modified 2026-12-26 for role-only AstrBot integration; AUTO-MAS b3b79d9.
from __future__ import annotations

#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file incorporates API compatibility knowledge from the following
#   projects. Password login is adapted for one-time local use; SMS login is
#   intentionally not used here:
#       taygedo-auto-attendance Copyright © 2026 zzstar101
#       NTE-Auto-Sign Copyright © 2026 Candy-QAQ
#       https://github.com/zzstar101/taygedo-auto-attendance
#       https://github.com/Candy-QAQ/NTE-Auto-Sign
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as published
#   by the Free Software Foundation, either version 3 of the License, or
#   (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

"""塔吉多只读适配：使用 refreshToken 或兼容的 JSON 凭据更新授权并读取角色。
不接收密码，不提交签到或领取时长。
"""


import asyncio
import hashlib
import json
import secrets
import string
import time
from collections.abc import Mapping

import httpx

from .transport import create_community_client, get_logger

logger = get_logger("塔吉多社区")

TAYGEDO_BASE_URL = "https://bbs-api.tajiduo.com"

REFRESH_TOKEN_URL = f"{TAYGEDO_BASE_URL}/usercenter/api/refreshToken"

GAME_ROLES_URL = f"{TAYGEDO_BASE_URL}/usercenter/api/v2/getGameRoles"
GAME_RECORD_CARDS_URL = f"{TAYGEDO_BASE_URL}/apihub/api/getGameRecordCard"

DEFAULT_GAME_ID = "1289"
TAYGEDO_GAME_IDS = ("1256", "1289")
TAYGEDO_GAME_NAMES = {
    "1256": "幻塔",
    "1289": "异环",
}
# 1257 未在已核对的角色卡响应中确认，暂不查询该游戏。
APP_VERSION = "1.1.0"
# 游戏角色列表接口使用 1.1.0；用户中心登录、刷新、角色卡和社区签到接口使用 1.2.5。
TAYGEDO_NATIVE_APP_VERSION = "1.2.5"

APP_USER_AGENT = "okhttp/4.12.0"

TAYGEDO_LOGIN_APP_VERSION = "1.2.5"
TAYGEDO_LOGIN_DS_SECRET = "pUds3dfMkl"


def parse_taygedo_credential(raw: str) -> dict[str, object]:
    """解析纯 refreshToken 或参考项目兼容的 JSON 凭据。"""

    text = str(raw or "").strip()
    if not text:
        return {}

    if text.startswith("{"):
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("塔吉多凭据 JSON 格式无效") from exc
        if not isinstance(value, dict):
            raise ValueError("塔吉多凭据必须是 JSON 对象")
        credential = dict(value)
    else:
        credential = {"refreshToken": text}

    aliases = {
        "refresh_token": "refreshToken",
        "access_token": "accessToken",
        "device_id": "deviceId",
        "cloud_token": "cloudToken",
        "cloud_user_id": "cloudUserId",
        "cloud_device_id": "cloudDeviceId",
        "role_name": "roleName",
    }
    for source, target in aliases.items():
        if target not in credential and credential.get(source) is not None:
            credential[target] = credential[source]

    for key in (
        "refreshToken",
        "accessToken",
        "uid",
        "deviceId",
        "gameId",
        "cloudToken",
        "cloudUserId",
        "cloudDeviceId",
        "cloudRemainingDuration",
        "roleName",
    ):
        if credential.get(key) is not None:
            credential[key] = str(credential[key]).strip()

    if isinstance(credential.get("roleIds"), str):
        credential["roleIds"] = [
            part.strip() for part in credential["roleIds"].split(",") if part.strip()
        ]

    # 丢弃不在已知游戏集合中的旧元数据，避免刷新凭据时复用未知角色名。
    if (
        credential.get("gameId") not in (None, "")
        and credential["gameId"] not in TAYGEDO_GAME_IDS
    ):
        credential.pop("gameId", None)
        credential.pop("roleName", None)
        credential.pop("roleIds", None)

    return credential


def _make_login_ds() -> str:
    timestamp = str(int(time.time()))
    alphabet = string.ascii_letters + string.digits
    nonce = "".join(secrets.choice(alphabet) for _ in range(8))
    signature = hashlib.md5(
        f"{timestamp}{nonce}{TAYGEDO_LOGIN_APP_VERSION}{TAYGEDO_LOGIN_DS_SECRET}".encode()
    ).hexdigest()
    return f"{timestamp},{nonce},{signature}"


def _is_code(value: object, expected: int) -> bool:
    """兼容上游以数字或字符串返回状态码。"""

    return str(value).strip() == str(expected)


async def refresh_taygedo_credential(
    raw: str,
    *,
    proxy: str | None = None,
) -> dict[str, object]:
    """用已有 refreshToken 获取最新 accessToken，并返回可保存凭据。"""

    credential = parse_taygedo_credential(raw)
    refresh_token = str(credential.get("refreshToken") or "").strip()
    if not refresh_token:
        raise ValueError("塔吉多凭据缺少 refreshToken")
    request_device_id = str(
        credential.get("deviceId") or credential.get("cloudDeviceId") or ""
    ).strip()
    if not request_device_id:
        # 参考客户端会复用设备标识；旧的纯 refreshToken 凭据没有该字段时，
        # 用 refreshToken 派生稳定值，避免每天以不同设备发起刷新。
        request_device_id = _stable_device_id(refresh_token)

    async with create_community_client(proxy=proxy) as client:
        response = await client.post(
            REFRESH_TOKEN_URL,
            headers={
                "accept": "application/json, text/plain, */*",
                "authorization": refresh_token,
                "deviceId": request_device_id,
                "appVersion": TAYGEDO_LOGIN_APP_VERSION,
                "platform": "android",
                "uid": str(credential.get("uid") or "0"),
                "debug-uid": "3",
                "ds": _make_login_ds(),
                "content-type": "application/x-www-form-urlencoded",
                "user-agent": APP_USER_AGENT,
            },
            timeout=30.0,
        )
        data: dict[str, object] | None = None
        try:
            data = _read_json(response, "塔吉多刷新 Token")
        except ValueError:
            if response.status_code not in (401, 402, 403):
                raise

        code = data.get("code") if data is not None else None
        if (
            response.is_success
            and data is not None
            and _is_code(code, 0)
            and isinstance(data.get("data"), dict)
        ):
            refreshed = data["data"]
        elif data is None:
            raise ValueError(f"塔吉多刷新 Token 被拒绝（HTTP {response.status_code}）")
        else:
            raise _api_error("塔吉多刷新 Token", response, data)

    access_token = str(refreshed.get("accessToken") or "").strip()
    if not access_token:
        raise ValueError("塔吉多刷新接口未返回 accessToken")
    credential["accessToken"] = access_token
    # 已核对的刷新协议会成对返回 accessToken/refreshToken；缺少轮换后的
    # refreshToken 时不能继续保存旧值，否则下一次续期可能再次使用已消费令牌。
    refresh_token_value = str(
        refreshed.get("refreshToken") or refreshed.get("refresh_token") or ""
    ).strip()
    if not refresh_token_value:
        raise ValueError("塔吉多刷新接口未返回 refreshToken")
    credential["refreshToken"] = refresh_token_value
    if refreshed.get("uid") is not None:
        credential["uid"] = str(refreshed["uid"])
    credential.setdefault("gameId", DEFAULT_GAME_ID)
    if not str(credential.get("deviceId") or "").strip():
        credential["deviceId"] = request_device_id
    # 刷新只负责认证字段；角色发现由后续社区游戏任务链路统一完成，
    # 避免刷新阶段重复请求角色接口并污染持久化元数据。
    return credential


def _taygedo_reason_is_auth_failure(reason: str) -> bool:
    """只识别明确的会话失效提示，避免普通业务失败触发刷新。"""

    text = str(reason or "").lower()
    return any(
        marker in text
        for marker in (
            "http 401",
            "http 402",
            "http 403",
            "code=401",
            "code=402",
            "code=4011",
            "code=403",
            "auth_expired",
            "access token",
            "access_token",
            "业务码 4011",
            "token失效",
            "token 已失效",
            "令牌失效",
            "授权失效",
            "登录失效",
            "登录已过期",
            "未登录",
            "未授权",
            "invalid token",
            "unauthorized",
            "invalid_token",
        )
    )


async def _get_taygedo_game_roles_with_status(
    access_token: str,
    uid: str,
    device_id: str,
    *,
    proxy: str | None,
) -> tuple[list[dict[str, str]], bool]:
    """读取带游戏归属的角色卡，旧接口仅作为兼容回退。"""

    async with create_community_client(proxy=proxy) as client:
        # 角色卡响应带有明确 gameId，是区分幻塔和异环的唯一可靠来源。
        try:
            response = await client.get(
                GAME_RECORD_CARDS_URL,
                params={"uid": uid},
                headers=_native_headers(
                    access_token,
                    uid,
                    device_id,
                ),
                timeout=30.0,
            )
            data = _read_json(response, "塔吉多游戏角色卡")
            raw_cards = data.get("data")
            if not _is_code(data.get("code"), 0):
                error = _api_error("塔吉多游戏角色卡", response, data)
                if _taygedo_reason_is_auth_failure(str(error)):
                    raise error
                raise ValueError("角色卡响应格式无效")
            if not _is_game_record_cards_payload(raw_cards):
                raise ValueError("角色卡响应格式无效")
            roles = [
                role
                for raw_role in _extract_role_records(raw_cards)
                if (role := _normalise_game_role(raw_role))
            ]
            if roles:
                return _deduplicate_game_roles(roles), True
            # 角色卡可能只返回未绑定的空卡，继续查询角色列表获取已绑定角色。
        except Exception as exc:
            # 角色卡的明确鉴权失败不能被静默降级，否则社区签到成功时不会触发恢复。
            if _taygedo_reason_is_auth_failure(str(exc)):
                raise
            logger.debug(f"获取塔吉多游戏角色卡跳过: {type(exc).__name__}")

        roles: list[dict[str, str]] = []
        failed_game_ids: set[str] = set()

        async def load_roles(
            game_id: str,
        ) -> tuple[list[dict[str, str]], bool]:
            try:
                response = await client.get(
                    GAME_ROLES_URL,
                    params={"gameId": game_id},
                    headers=_native_headers(
                        access_token,
                        uid,
                        device_id,
                        app_version=APP_VERSION,
                    ),
                    timeout=30.0,
                )
                data = _read_json(response, f"塔吉多角色({game_id})")
                if not _is_code(data.get("code"), 0):
                    error = _api_error(f"塔吉多角色({game_id})", response, data)
                    if _taygedo_reason_is_auth_failure(str(error)):
                        raise error
                    return [], False
                # getGameRoles 的响应只返回 roleId/roleName，游戏归属由本次查询参数决定。
                roles = [
                    role
                    for raw_role in _extract_role_records(data.get("data"))
                    if (
                        role := _normalise_game_role(
                            raw_role,
                            expected_game_id=game_id,
                        )
                    )
                ]
                return roles, True
            except Exception as exc:
                # 保留明确的鉴权失败给上层的一次受控 refresh；普通单游戏失败继续部分回退。
                if _taygedo_reason_is_auth_failure(str(exc)):
                    raise
                logger.debug(f"获取塔吉多游戏角色 {game_id} 跳过: {type(exc).__name__}")
                return [], False

        # 旧接口按请求参数返回角色；最终按游戏 ID 和角色 ID 去重，避免重复映射。
        role_batches = await asyncio.gather(
            *(load_roles(game_id) for game_id in TAYGEDO_GAME_IDS)
        )
        for game_id, (batch, query_ok) in zip(
            TAYGEDO_GAME_IDS, role_batches, strict=True
        ):
            roles.extend(batch)
            if not query_ok:
                failed_game_ids.add(game_id)

    return _deduplicate_game_roles(roles), not failed_game_ids


def _is_game_record_cards_payload(value: object) -> bool:
    """判断角色卡响应是否是可解析的列表或包装对象。"""

    if isinstance(value, list):
        return True
    if not isinstance(value, dict):
        return False
    return any(
        key in value
        for key in (
            "gameId",
            "game_id",
            "gameID",
            "gameName",
            "bindRoleInfo",
            "roles",
            "cards",
            "list",
            "roleList",
            "data",
        )
    )


def _extract_role_records(
    value: object, fallback_game_id: str = ""
) -> list[dict[str, object]]:
    """兼容角色卡、roles、cards、list 和 bindRoleInfo 的返回结构。"""

    if isinstance(value, list):
        records: list[dict[str, object]] = []
        for item in value:
            records.extend(_extract_role_records(item, fallback_game_id))
        return records
    if not isinstance(value, dict):
        return []

    game_id = str(
        value.get("gameId")
        or value.get("game_id")
        or value.get("gameID")
        or fallback_game_id
    ).strip()
    records: list[dict[str, object]] = []
    bind_role = value.get("bindRoleInfo")
    if isinstance(bind_role, str):
        try:
            bind_role = json.loads(bind_role)
        except json.JSONDecodeError:
            bind_role = None
    if bind_role not in (None, ""):
        bind_records = _extract_role_records(bind_role, game_id)
        if game_id:
            # 角色卡的 gameId 是游戏归属的权威字段，不能被嵌套旧字段覆盖。
            for record in bind_records:
                record["gameId"] = game_id
        if value.get("gameName"):
            for record in bind_records:
                record.setdefault("gameName", value["gameName"])
        records.extend(bind_records)
    if any(value.get(key) not in (None, "") for key in ("roleId", "role_id", "roleID")):
        records.append({**value, "gameId": game_id})

    for key in ("roles", "cards", "list", "roleList", "data"):
        if key in value:
            child_records = _extract_role_records(value[key], game_id)
            if game_id:
                for record in child_records:
                    record["gameId"] = game_id
            records.extend(child_records)
    for key in ("roleInfo", "role"):
        if key in value:
            child_records = _extract_role_records(value[key], game_id)
            if game_id:
                for record in child_records:
                    record["gameId"] = game_id
            records.extend(child_records)
    return records


def _normalise_game_role(
    raw_role: Mapping[str, object],
    fallback_game_id: str = "",
    *,
    expected_game_id: str | None = None,
    require_reported_game_id: bool = False,
) -> dict[str, str] | None:
    reported_game_id = str(
        raw_role.get("gameId")
        or raw_role.get("game_id")
        or raw_role.get("gameID")
        or ""
    ).strip()
    if expected_game_id and reported_game_id and reported_game_id != expected_game_id:
        return None
    if require_reported_game_id and not reported_game_id:
        return None
    game_id = str(expected_game_id or reported_game_id or fallback_game_id).strip()
    role_id = str(
        raw_role.get("roleId")
        or raw_role.get("role_id")
        or raw_role.get("roleID")
        or ""
    ).strip()
    if game_id not in TAYGEDO_GAME_IDS or not role_id:
        return None
    role_name = next(
        (
            str(raw_role.get(key)).strip()
            for key in ("roleName", "role_name", "nickname", "characterName", "name")
            if raw_role.get(key) not in (None, "")
        ),
        "",
    )
    return {
        "gameId": game_id,
        # 角色卡的 gameName 是已确认响应中的展示来源；缺失时才使用安全回退。
        "gameName": _taygedo_game_name(game_id, raw_role.get("gameName")),
        "roleId": role_id,
        "roleName": role_name,
    }


def _taygedo_game_name(game_id: str, reported_name: object = "") -> str:
    """按已确认游戏 ID 返回稳定名称，未知 ID 才采用服务端名称。"""

    known_name = TAYGEDO_GAME_NAMES.get(game_id)
    if known_name:
        return known_name
    name = str(reported_name or "").strip()
    return name or f"游戏({game_id})"


def _deduplicate_game_roles(roles: list[dict[str, str]]) -> list[dict[str, str]]:
    # 只在同一 gameId 内去重；不同游戏即使角色 ID 相同也必须分别展示。
    seen: set[tuple[str, str]] = set()
    unique: list[dict[str, str]] = []
    for role in roles:
        game_id = role.get("gameId", "")
        role_id = role.get("roleId", "")
        key = (game_id, role_id)
        if not role_id or key in seen:
            continue
        seen.add(key)
        unique.append(role)
    return unique


def _native_headers(
    access_token: str,
    uid: str,
    device_id: str,
    *,
    app_version: str = TAYGEDO_NATIVE_APP_VERSION,
) -> dict[str, str]:
    headers = {
        "accept": "application/json, text/plain, */*",
        "authorization": access_token,
        "uid": uid,
        "deviceid": device_id,
        "appversion": app_version,
        "platform": "android",
        "user-agent": APP_USER_AGENT,
    }
    # 旧版角色列表不携带 DS；角色卡与社区打卡使用 1.2.5 原生签名。
    if app_version == TAYGEDO_NATIVE_APP_VERSION:
        headers["ds"] = _make_login_ds()
    return headers


def _read_json(response: httpx.Response, endpoint: str) -> dict[str, object]:
    try:
        data = response.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"{endpoint}返回了无效 JSON（HTTP {response.status_code}）"
        ) from exc
    if not isinstance(data, dict):
        raise TypeError(f"{endpoint}返回格式无效（HTTP {response.status_code}）")
    return data


def _api_error(
    endpoint: str, response: httpx.Response, data: Mapping[str, object]
) -> ValueError:
    message = str(data.get("msg") or data.get("message") or "请求失败").strip()
    code = data.get("code", "unknown")
    return ValueError(
        f"{endpoint}失败（HTTP {response.status_code}，code={code}）：{message}"
    )


def _stable_device_id(seed: str) -> str:
    digest = hashlib.sha256(str(seed).encode("utf-8")).hexdigest().upper()
    return digest[:32]
