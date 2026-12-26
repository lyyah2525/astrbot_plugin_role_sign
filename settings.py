"""Snapshot of the AstrBot configuration for one plugin lifetime."""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass

from .lan import private_ip


def valid_time(value):
    return isinstance(value, str) and bool(
        re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value)
    )


@dataclass(frozen=True)
class Settings:
    master: bool = True
    clock: str = "08:30"
    policy: str = "全部"
    merge: bool = True
    reward: bool = True
    expiry: bool = True
    interval: int = 3
    spacing: int = 2
    concurrency: int = 3
    days: int = 30
    lan_ip: str = ""
    lan_port: int = 6199
    errors: tuple = ()

    @classmethod
    def load(cls, config=None):
        data = config if isinstance(config, dict) else {}
        # Keep the split fields in the schema until AstrBot has loaded them.
        # v1.1: clock=HH:MM; v1.2: clock="split"; v1.3: clock=HH:MM.
        schedule = data.get("schedule", {})
        clock = None
        if isinstance(schedule, dict):
            clock = schedule.get("clock", cls.clock)
            if clock == "split" or (
                "clock" not in schedule and ("hour" in schedule or "minute" in schedule)
            ):
                h, m = schedule.get("hour"), schedule.get("minute")
                clock = f"{h}:{m}" if isinstance(h, str) and isinstance(m, str) else ""
        issues = []
        if not valid_time(clock):
            clock = ""
            issues.append("schedule.clock")
        if isinstance(schedule, dict) and (
            schedule.get("clock", cls.clock) != clock
            or schedule.get("hour")
            or schedule.get("minute")
        ):
            data = dict(data, schedule=dict(schedule, clock=clock, hour="", minute=""))
        # The dashboard reads config.schema. Keep a non-grid legacy time visible
        # and selectable on this instance without modifying the schema on disk.
        schema = getattr(config, "schema", None)
        if isinstance(schema, dict) and "clock" in schema.get("schedule", {}).get(
            "items", {}
        ):
            view = deepcopy(schema)
            field = view["schedule"]["items"]["clock"]
            options = [f"{h:02}:{m:02}" for h in range(24) for m in range(0, 60, 5)]
            if clock and clock not in options:
                options.append(clock)
                options.sort()
            field["options"] = options
            object.__setattr__(config, "schema", view)
        legacy = data.get("notifications")
        if legacy in ("全部", "异常", "关闭"):
            messages = data.get("messages")
            data = dict(
                data,
                messages={
                    **(messages if isinstance(messages, dict) else {}),
                    "policy": legacy,
                },
                notifications="",
            )
        if data is not config and hasattr(config, "save_config"):
            config.save_config(data)

        def read(group, key, check, fallback):
            section = data.get(group, {})
            value = (
                section.get(key, getattr(cls, key))
                if isinstance(section, dict)
                else None
            )
            if check(value):
                return value
            issues.append(group + "." + key)
            return fallback

        def flag(group, key):
            return read(group, key, lambda v: type(v) is bool, False)

        def limit(key, low, high):
            return read(
                "execution",
                key,
                lambda v: type(v) is int and low <= v <= high,
                getattr(cls, key),
            )

        days = read(
            "history", "days", lambda v: str(v) in ("7", "15", "30", "60", "90"), 90
        )
        lan_ip = read("lan", "lan_ip", lambda x: x == "" or private_ip(x), "")
        port = read(
            "lan",
            "lan_port",
            lambda x: type(x) is int and 1024 <= x <= 65535,
            cls.lan_port,
        )
        if "lan.lan_port" in issues:
            lan_ip = ""
        return cls(
            lan_ip=lan_ip,
            lan_port=port,
            master=flag("schedule", "master"),
            clock=clock,
            policy=read(
                "messages", "policy", lambda v: v in ("全部", "异常", "关闭"), "关闭"
            ),
            merge=flag("messages", "merge"),
            reward=flag("messages", "reward"),
            expiry=flag("messages", "expiry"),
            interval=limit("interval", 1, 30),
            spacing=limit("spacing", 0, 30),
            concurrency=limit("concurrency", 1, 10),
            days=int(days),
            errors=tuple(issues),
        )

    def schedule_summary(self):
        return [
            "自动签到总开关：" + ("开启" if self.master else "关闭 · 仍可手动签到"),
            "默认时间："
            + (f"每天 {self.clock}" if self.clock else "无效 · 请管理员重新选择时间"),
        ]

    def summary(self):
        def on(v):
            return "开启" if v else "关闭"

        policy = {
            "全部": "全部有结果或异常的账号",
            "异常": "仅有异常的账号",
            "关闭": "关闭",
        }[self.policy]
        if self.policy == "关闭":
            reminder = "仍会单独提醒一次" if self.expiry else "不发送任何自动通知"
        else:
            reminder = (
                "计入异常结果，不重复通知"
                if self.expiry
                else "不单独提醒，仍计入异常结果"
            )
        return "\n".join(
            [
                "⚙️ 全局设置",
                *self.schedule_summary(),
                "新账号首次选角默认启用定时，可在选角前手动关闭。",
                "",
                "自动签到结果通知：" + policy,
                f"授权失效提醒：{on(self.expiry)} · {reminder}",
                "合并通知："
                + (
                    "开启 · 同私聊同计划时间，最多等 120 秒"
                    if self.merge
                    else "关闭 · 按账号分别通知"
                ),
                "签到结果中的奖励："
                + ("显示社区返回的明细" if self.reward else "隐藏，仍可查记录"),
                "",
                f"同账号角色处理间隔：{self.interval} 秒 · 不低于社区要求",
                "自动任务启动间隔："
                + (f"{self.spacing} 秒" if self.spacing else "不额外等待"),
                f"同时处理上限：{self.concurrency} 个账号 · 所有用户共享",
                f"记录保留：{self.days} 天 · 含今天",
                "查看本人计划：/社签 自动",
                "",
                "以上时间均为北京时间",
            ]
        )
