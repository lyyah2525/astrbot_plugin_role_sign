# Modified 2026-12-26 for role-only AstrBot integration; AUTO-MAS b3b79d9.
from __future__ import annotations

#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2025 DLmaster361
#   Copyright © 2025-2026 AUTO-MAS Team
#   This file incorporates work covered by the following copyright and
#   permission notice:
#
#       Kuro-autosignin Copyright © 2024 mxyooR
#       https://github.com/mxyooR/Kuro-autosignin
#
#       Kuro-API-Collection Copyright © 2024 TomyJan
#       https://github.com/TomyJan/Kuro-API-Collection
#
#       Kuro_login Copyright (c) 2025 MX
#       https://github.com/mxyooR/Kuro_login
#
#       Yunzai-Kuro-Plugin Copyright © 2024 TomyJan (MPL-2.0)
#       https://github.com/TomyJan/Yunzai-Kuro-Plugin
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
import json
import uuid
from datetime import datetime

import httpx

from .constants import UTC8
from .transport import format_exception_reason, get_logger

logger = get_logger("库街区社区")


def _log_kuro_exception(stage: str, error: Exception) -> str:
    """按异常类型记录库街区失败，并返回安全的非空原因。"""

    expected = isinstance(
        error,
        (ValueError, httpx.HTTPError, TimeoutError, ConnectionError),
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


def _safe_json(response: httpx.Response) -> dict[str, object]:
    """解析库街区响应；非 JSON（通常是风控/维护页）时给出可读错误。"""

    try:
        data = response.json()
    except ValueError as exc:
        try:
            response_preview = response.text[:512].lower()
        except (UnicodeError, httpx.StreamError):
            response_preview = ""
        if any(
            marker in response_preview
            for marker in ("captcha", "geetest", "安全验证", "风控", "challenge")
        ):
            raise _KuroRiskError("库街区请求触发风控或安全验证，请稍后重试") from exc
        raise ValueError(
            f"库街区返回了非 JSON 响应（HTTP {response.status_code}），疑似风控或服务维护"
        ) from exc
    if not isinstance(data, dict):
        raise TypeError("库街区返回了异常响应格式，疑似风控或服务维护")
    return data


def _is_kuro_code(value: object, expected: int) -> bool:
    """兼容库街区接口以数字或字符串返回业务码。"""

    return str(value).strip() == str(expected)


class _KuroAuthError(ValueError):
    """库街区凭据或用户会话已不能继续使用。"""


class _KuroRiskError(ValueError):
    """库街区请求被风控或安全校验拦截。"""


_KURO_RISK_MARKERS = (
    "风控",
    "安全验证",
    "短信验证",
    "需要验证",
    "频繁",
    "captcha",
    "security",
    "risk",
)


def _kuro_device_identifiers(token: str) -> tuple[str, str]:
    """从同一 Token 派生稳定的设备码和请求标识，不改变配置存储格式。"""

    return (
        str(uuid.uuid3(uuid.NAMESPACE_URL, f"auto-mas:kuro:devcode:{token}")),
        str(uuid.uuid3(uuid.NAMESPACE_URL, f"auto-mas:kuro:distinct:{token}")),
    )


def _kuro_request_headers(
    template: dict[str, str],
    token: str,
    dev_code: str,
    distinct_id: str = "",
) -> dict[str, str]:
    """为一次请求注入同一组运行期认证和设备字段。"""

    headers = template.copy()
    headers.update({"token": token, "devcode": dev_code})
    if distinct_id:
        headers["distinct_id"] = distinct_id
    return headers


def _raise_kuro_response_error(
    response: httpx.Response,
    data: dict[str, object],
    stage: str,
    *,
    allow_already_signed: bool = False,
) -> None:
    """将库街区业务码转换为可区分的领域异常。"""

    code = data.get("code")
    message = _kuro_response_message(data, f"HTTP {response.status_code}")
    lowered_message = message.lower()
    if response.status_code in (403, 429) and (
        response.status_code == 429
        or any(marker in lowered_message for marker in _KURO_RISK_MARKERS)
    ):
        raise _KuroRiskError(
            f"库街区请求触发频率限制或风控（HTTP {response.status_code}），请稍后重试"
        )
    if response.status_code in (401, 403):
        raise _KuroAuthError("库街区 Token 已失效，请重新获取 Token")
    if not response.is_success:
        raise ValueError(
            f"{stage}失败（HTTP {response.status_code}，code={code}）：{message}"
        )
    if _is_kuro_code(code, 200) or (allow_already_signed and _is_kuro_code(code, 1511)):
        return

    if _is_kuro_code(code, 220):
        if any(marker in lowered_message for marker in _KURO_RISK_MARKERS):
            raise _KuroRiskError("库街区请求触发风控或安全验证（code=220），请稍后重试")
        raise _KuroAuthError(
            "库街区 Token 已失效（code=220）；库街区 APP 端再次登录可能使旧 Token 失效，请重新获取 Token"
        )
    if _is_kuro_code(code, 1513):
        raise _KuroAuthError("库街区用户信息异常（code=1513），请重新获取 Token")
    raise ValueError(
        f"{stage}失败（HTTP {response.status_code}，code={code}）：{message}"
    )


def _kuro_result_status(error: Exception) -> str:
    """将库街区领域异常映射为现有通知结果状态。"""

    return "风控" if isinstance(error, _KuroRiskError) else "失败"


def _kuro_response_message(data: dict[str, object], fallback: str) -> str:
    """读取接口给出的短错误信息，不回显完整响应正文。"""

    message = data.get("msg", data.get("message", fallback))
    return str(message or "").strip() or fallback


def _extract_kuro_role_records(value: object) -> list[dict[str, object]]:
    """兼容角色列表的数组及已确认的常见包装字段。"""

    if value is None:
        return []
    if isinstance(value, list):
        records: list[dict[str, object]] = []
        for item in value:
            if isinstance(item, (dict, list)):
                records.extend(_extract_kuro_role_records(item))
        return records
    if not isinstance(value, dict):
        raise TypeError("库街区角色列表响应格式无效")

    if any(value.get(key) not in (None, "") for key in ("roleId", "role_id", "roleID")):
        return [value]

    for key in ("roles", "roleList", "role_list", "list", "data", "roleInfo", "role"):
        if key in value:
            return _extract_kuro_role_records(value[key])
    return []


def _normalise_kuro_role(
    raw_role: dict[str, object],
    requested_game_id: str,
) -> dict[str, object] | None:
    """按本次请求的游戏 ID 归一化角色，拒绝跨游戏猜测。"""

    reported_game_id = str(
        raw_role.get("gameId")
        or raw_role.get("game_id")
        or raw_role.get("gameID")
        or ""
    ).strip()
    if reported_game_id and reported_game_id != requested_game_id:
        return None

    game_id = reported_game_id or requested_game_id
    if game_id not in GAME_CONFIG:
        return None

    role_id = str(
        raw_role.get("roleId")
        or raw_role.get("role_id")
        or raw_role.get("roleID")
        or ""
    ).strip()
    if not role_id:
        return None

    role = dict(raw_role)
    role["gameId"] = game_id
    role["gameName"] = GAME_CONFIG[game_id]["name"]
    role["roleId"] = role_id
    for source, target in (
        ("server_id", "serverId"),
        ("server_name", "serverName"),
        ("role_name", "roleName"),
    ):
        if target not in role and role.get(source) not in (None, ""):
            role[target] = role[source]
    for key in ("serverId", "serverName", "roleName"):
        if role.get(key) not in (None, ""):
            role[key] = str(role[key]).strip()
    return role


USER_INFO_URL = "https://api.kurobbs.com/user/mineV2"
ROLE_LIST_URL = "https://api.kurobbs.com/user/role/findRoleList"
SIGN_URL = "https://api.kurobbs.com/encourage/signIn/v2"
SIGN_RECORD_URL = "https://api.kurobbs.com/encourage/signIn/queryRecordV2"

GAME_CONFIG = {
    "2": {"name": "战双帕弥什"},
    "3": {"name": "鸣潮"},
}

# 请求头模板
BBS_HEADERS = {
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh-Hans;q=0.9",
    "User-Agent": "okhttp/3.11.0",
    "Host": "api.kurobbs.com",
    "Connection": "keep-alive",
    "Accept-Encoding": "gzip, deflate, br",
    "Content-Type": "application/x-www-form-urlencoded",
    "source": "android",
    "osversion": "Android",
    "model": "2211133C",
    "version": "2.2.0",
    "versioncode": "2200",
    "channelid": "1",
    "lang": "zh-Hans",
    "countrycode": "CN",
}

GAME_HEADERS = {
    **BBS_HEADERS,
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://web-static.kurobbs.com",
    "X-Requested-With": "com.kurogame.kjq",
    "Sec-Fetch-Site": "same-site",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; 2211133C Build/TKQ1.220905.001; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/114.0.5735.131 "
        "Mobile Safari/537.36 Kuro/1.0.9 KuroGameBox/1.0.9"
    ),
}


def validate_kuro_credential(token: str) -> str:
    """校验库街区凭据的本地格式，不探测上游有效期。"""

    value = str(token or "").strip()
    if not value:
        raise ValueError("库街区 Token 为空")
    parse_kuro_credential(value)
    return value


def parse_kuro_credential(raw: str) -> tuple[str, str, str]:
    """兼容旧 Token 和包含登录设备标识的凭据 JSON。"""
    value = raw.strip()
    if value.startswith("{"):
        try:
            data = json.loads(value)
        except ValueError:
            raise ValueError("库街区凭据 JSON 格式无效") from None
        token = data.get("token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("库街区凭据缺少 Token")
        token = token.strip()
        device, distinct = _kuro_device_identifiers(token)
        credential = (
            token,
            str(data.get("devCode") or device),
            str(data.get("distinctId") or distinct),
        )
    else:
        credential = (value, *_kuro_device_identifiers(value))
    # 请求头仅接受无空白的可见 ASCII，提前拒绝以免协议异常回显凭据。
    if any(
        not part or any(char < "!" or char > "~" for char in part)
        for part in credential
    ):
        raise ValueError("库街区 Token 或设备标识格式无效")
    return credential


# ==================== 签到主流程 ====================


async def _get_user_info(
    token: str,
    dev_code: str,
    distinct_id: str,
    client: httpx.AsyncClient,
) -> dict[str, object]:
    """获取用户信息"""
    headers = _kuro_request_headers(BBS_HEADERS, token, dev_code, distinct_id)

    response = await client.post(
        USER_INFO_URL,
        headers=headers,
        content="",
        timeout=30.0,
    )
    rsp = _safe_json(response)

    _raise_kuro_response_error(response, rsp, "获取用户信息")

    data = rsp.get("data", {})
    if not isinstance(data, dict):
        raise TypeError("库街区用户信息响应格式无效")
    profile = data.get("mine")
    if not isinstance(profile, dict):
        profile = data
    user_id = profile.get("userId") or data.get("userId")
    if user_id in (None, ""):
        raise ValueError("库街区用户信息缺少 userId")
    nick_name = (
        profile.get("nickName")
        or profile.get("userName")
        or data.get("nickName")
        or data.get("userName")
        or user_id
    )
    return {"userId": str(user_id).strip(), "nickName": str(nick_name).strip()}


async def _get_kuro_sign_reward(
    token: str,
    dev_code: str,
    distinct_id: str,
    game_id: str,
    server_id: str,
    role_id: str,
    user_id: str,
    client: httpx.AsyncClient,
    *,
    strict: bool = False,
) -> str:
    """查询库街区今日签到记录，把今日物品格式化为 `名称x数量`。"""

    headers = _kuro_request_headers(GAME_HEADERS, token, dev_code, distinct_id)
    body = {
        "gameId": game_id,
        "serverId": server_id,
        "roleId": role_id,
        "userId": user_id,
    }

    try:
        response = await client.post(
            SIGN_RECORD_URL,
            headers=headers,
            data=body,
            timeout=30.0,
        )
        rsp = _safe_json(response)
        _raise_kuro_response_error(response, rsp, "获取库街区签到奖励")
    except Exception as e:
        if strict:
            raise
        logger.debug(f"获取库街区签到奖励失败: {e}")
        return ""

    records = rsp.get("data")
    if not isinstance(records, list):
        if strict:
            raise ValueError("签到记录结构异常")
        return ""

    today = datetime.now(tz=UTC8).strftime("%Y-%m-%d")
    rewards: list[str] = []
    signed = False
    for record in records:
        if not isinstance(record, dict):
            if strict:
                raise ValueError("签到记录结构异常")
            continue
        sign_date = str(record.get("sigInDate") or "").strip().split(" ", 1)[0]
        if strict:
            datetime.strptime(sign_date, "%Y-%m-%d")
        if sign_date != today:
            continue
        signed = True
        name = str(record.get("goodsName") or "").strip()
        if not name:
            continue
        try:
            count = int(record.get("goodsNum", 1))
        except (TypeError, ValueError):
            count = 1
        reward = f"{name}x{count}"
        if reward not in rewards:
            rewards.append(reward)

    if strict and signed and not rewards:
        return "今日有签到记录，未返回奖励名称"
    return "、".join(rewards)


async def _do_sign(
    token: str,
    dev_code: str,
    game_id: str,
    server_id: str,
    role_id: str,
    user_id: str,
    account: str,
    game_cfg: dict[str, object],
    client: httpx.AsyncClient,
    *,
    distinct_id: str = "",
) -> dict[str, object]:
    """执行库街区签到"""

    headers = _kuro_request_headers(GAME_HEADERS, token, dev_code, distinct_id)

    # 库街区服务端按北京时间计月，本地时区可能不同，统一使用 UTC+8
    req_month = datetime.now(tz=UTC8).strftime("%m")
    body = {
        "gameId": game_id,
        "serverId": server_id,
        "roleId": role_id,
        "userId": user_id,
        "reqMonth": req_month,
    }

    response = await client.post(
        SIGN_URL,
        headers=headers,
        data=body,
        timeout=30.0,
    )
    rsp = _safe_json(response)

    code = rsp.get("code", -1)

    _raise_kuro_response_error(
        response,
        rsp,
        f"{game_cfg['name']}签到",
        allow_already_signed=True,
    )

    if _is_kuro_code(code, 200):
        reward = await _get_kuro_sign_reward(
            token,
            dev_code,
            distinct_id,
            game_id,
            server_id,
            role_id,
            user_id,
            client,
        )
        if not reward:
            data = rsp.get("data", {})
            if isinstance(data, dict):
                reward_name = data.get("rewardName", "")
                reward_cnt = data.get("rewardCnt", 1)
                if reward_name:
                    reward = f"{reward_name}x{reward_cnt}"
        logger.info(f"{account} {game_cfg['name']} 签到成功")
        return {
            "account": account,
            "game": game_cfg["name"],
            "platform": "库街区",
            "status": "成功",
            "reward": reward,
            "reason": "",
        }
    elif _is_kuro_code(code, 1511):
        reward = await _get_kuro_sign_reward(
            token,
            dev_code,
            distinct_id,
            game_id,
            server_id,
            role_id,
            user_id,
            client,
        )
        # 今日已签到
        return {
            "account": account,
            "game": game_cfg["name"],
            "platform": "库街区",
            "status": "已签到",
            "reward": reward,
            "reason": "",
        }
    else:
        message = _kuro_response_message(rsp, f"错误码 {code}")
        logger.warning(f"{account} {game_cfg['name']} 签到失败: {message}")
        raise ValueError("签到被拒绝")
