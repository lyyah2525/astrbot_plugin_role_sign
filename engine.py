from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

import httpx

from .providers import (
    AUTH_ERRORS,
    PROVIDERS,
    UTC8,
    AuthError,
    ValidationRequired,
    m,
    safe,
)
from .providers.miyoushe_qr import QRFailure
from .store import Notice, Store, heading, now, number, outcome_text


@dataclass
class Job:
    account: object
    rows: list
    auto: bool
    day: str
    stamp: int = 0
    counts: Counter = field(default_factory=Counter)
    error: bool = False
    expired: bool = False
    details: list = field(default_factory=list)
    warning: str = ""
    previous: list = field(default_factory=list)
    rendered: bool = False

    def notifiable(self, settings):
        if self.expired and settings.expiry:
            return True
        if settings.policy == "关闭":
            return False
        return self.error or (settings.policy == "全部" and bool(self.counts))


class Engine(Store):
    def __init__(self, folder, settings=None):
        super().__init__(folder, settings)
        self.busy = set()
        self.closed = False
        self.capacity = asyncio.Semaphore(self.settings.concurrency)
        self.start_lock = asyncio.Lock()
        self.next_start = 0.0

    async def pace(self):
        # Reserve a slot first, then space *actual* starts, not task creation.
        async with self.start_lock:
            clock = asyncio.get_running_loop().time
            delay = self.next_start - clock()
            if delay > 0:
                await asyncio.sleep(delay)
            self.next_start = clock() + self.settings.spacing

    def queued(self, at, *, startup=False):
        # Only admitted jobs survive reload; never backfill offline schedules.
        admitted = {a["id"] for a in self.due(at, enqueue=not startup)}
        jobs = []
        with self.db:
            for item in self.db.execute(
                "SELECT * FROM scheduled ORDER BY stamp,account"
            ).fetchall():
                a = self.one("SELECT * FROM accounts WHERE id=?", item["account"])
                stamp = item["stamp"]
                day = datetime.fromtimestamp(stamp, UTC8).date()
                if (
                    not a
                    or not a["due"]
                    or not a["active"]
                    or day != at.date()
                    or item["generation"] != a["generation"]
                    or item["plan"] != a["plan"]
                ):
                    self.db.execute(
                        "DELETE FROM scheduled WHERE account=?", (item["account"],)
                    )
                    continue
                if not startup and a["id"] not in admitted:
                    continue
                members = json.loads(item["members"])
                rows = [
                    r
                    for r in self.roles(a["id"], True)
                    if members.get(str(r["id"])) == r["epoch"]
                ]
                if not rows:
                    self.db.execute("DELETE FROM scheduled WHERE account=?", (a["id"],))
                    continue
                jobs.append(Job(a, rows, True, day.isoformat(), stamp))
        return jobs

    def finish(self, job):
        with self.db:
            self.db.execute(
                "DELETE FROM scheduled WHERE account=? AND stamp=? AND plan=?",
                (job.account["id"], job.stamp, job.account["plan"]),
            )

    def snapshot(self, a, requested=None, auto=False):
        rows = self.roles(a["id"], True)
        if requested is not None:
            rows = [r for r in rows if r["num"] == number(requested, "R")]
            if not rows:
                raise Notice("角色未获授权或不属于该账号，未签到。")
        return Job(a, rows, auto, now().date().isoformat())

    def live(self, a):
        if self.closed:
            return False
        return bool(
            self.one(
                "SELECT 1 FROM accounts WHERE id=? AND owner=? AND generation=? AND active=1",
                a["id"],
                a["owner"],
                a["generation"],
            )
        )

    def permitted(self, job, row):
        a = job.account
        if not self.live(a) or now().date().isoformat() != job.day:
            return False
        return bool(
            self.one(
                """SELECT 1 FROM roles r JOIN choices c ON c.role=r.id JOIN accounts a ON a.id=r.account
                WHERE a.id=? AND r.id=? AND r.epoch=? AND r.identity=? AND r.valid=1 AND (?=0 OR (a.plan=? AND a.due>0))""",
                a["id"],
                row["id"],
                row["epoch"],
                row["identity"],
                int(job.auto),
                a["plan"],
            )
        )

    async def bind_raw(
        self, owner, origin, channel, alias, raw, old=None, valid=lambda: True
    ):
        session = PROVIDERS[channel](raw)
        await session.login()
        if self.closed or not valid():
            raise Notice("授权请求已失效，未更新。")
        uid = session.uid
        if old is not None and old["subject"] != self.tag(channel, uid):
            if channel == "米游社":
                raise QRFailure("M08")
            raise Notice("登录账号不一致，未覆盖原绑定。")
        if channel == "米游社":
            verified = await self.verify_mi(session, uid)
        else:
            # A replacement credential must pass read-only discovery before
            # changing the previous account, its choices or its schedule.
            try:
                items = await session.roles()
                verified = {role.key: role for role in items}
                if session.uid != uid or len(verified) != len(items):
                    raise ValueError
            except AUTH_ERRORS:
                raise Notice("请先在社区完成授权或人工验证，未更新绑定。") from None
            except (
                httpx.HTTPError,
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
            ):
                raise Notice("无法核实角色列表，未更新绑定。请稍后重新授权。") from None
        if self.closed or not valid():
            raise Notice("授权请求已失效，未更新。")
        if old is not None and old["id"] in self.busy:
            raise Notice("该账号正在执行任务，未覆盖授权，请稍后重登。")
        previous = self.roles(old["id"]) if old is not None else []
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            aid = self.bind(owner, origin, channel, alias, session, old)
            self.sync(self.account(owner, aid), verified)
        message = "重登成功" if old is not None else "绑定成功"
        return self.role_view(
            self.account(owner, aid),
            message=(
                message + "，未触发签到。\n" + self.changes(aid, previous)
            ).rstrip(),
        )

    @staticmethod
    async def verify_mi(session, uid):
        try:
            items = await session.roles()
            if session.uid != uid:
                raise QRFailure("M08")
            verified = {role.key: role for role in items}
            if len(verified) != len(items):
                raise QRFailure("M12")
        except m.ExchangeError as exc:
            raise QRFailure(exc.code, exc) from None
        except (ValidationRequired, m._RiskControlError):
            raise QRFailure("M10") from None
        except AuthError as exc:
            if isinstance(exc.__cause__, m.ExchangeError):
                raise QRFailure(exc.__cause__.code, exc.__cause__) from None
            raise QRFailure("M11") from None
        except (
            httpx.HTTPError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ):
            raise QRFailure("M12") from None
        return verified

    async def discover(self, a):
        session = PROVIDERS[a["channel"]](self.box.decrypt(a["credential"]).decode())
        await session.login()
        if self.tag(a["channel"], session.uid) != a["subject"]:
            raise AuthError

        def save_renewal():
            if (
                self.live(a)
                and self.tag(a["channel"], session.uid) == a["subject"]
                and session.raw.encode() != self.box.decrypt(a["credential"])
            ):
                self.db.execute(
                    "UPDATE accounts SET credential=? WHERE id=?",
                    (self.box.encrypt(session.raw.encode()), a["id"]),
                )

        mi = a["channel"] == "米游社"
        try:
            items = await session.roles()
        finally:
            # Other communities may rotate refresh tokens before discovery completes.
            if not mi:
                with self.db:
                    save_renewal()
        if not self.live(a):
            raise Notice("绑定已改变，任务停止。")
        if self.tag(a["channel"], session.uid) != a["subject"]:
            raise AuthError
        mapping = {role.key: role for role in items}
        if len(mapping) != len(items):
            raise ValueError("角色标识重复")
        with self.db:
            if mi:
                save_renewal()
            self.sync(a, mapping)
        return session, mapping

    def record(self, tag, row, state, detail=""):
        with self.db:
            self.db.execute(
                "UPDATE ledger SET state=?,detail=CASE WHEN role=? THEN ? ELSE '' END WHERE tag=?",
                (state, row["id"], safe(detail), tag),
            )
        if state in ("成功", "已签") and not self.settings.reward:
            detail = ""
        return state, outcome_text(state, safe(detail))

    async def single(self, job, row, session, role):
        a = job.account
        tag = self.tag(a["subject"], row["identity"], job.day)
        prev = self.one("SELECT * FROM ledger WHERE tag=?", tag)
        if prev and prev["state"] in ("成功", "已签"):
            return "已签", "今日已签，无需重复提交"
        checked = await session.status(role)
        if not self.permitted(job, row):
            return "取消", "授权或排程已变更，已跳过"
        # Reserve synchronously before the first await capable of making a write.
        # A crash after this commit leaves an uncertain result, not a retry ticket.
        with self.db:
            changed = self.db.execute(
                """INSERT INTO ledger(tag,day,role,state) VALUES(?,?,?,'待核实')
                ON CONFLICT(tag) DO UPDATE SET state='待核实',role=excluded.role,detail='' WHERE ledger.state='失败' """,
                (tag, job.day, row["id"]),
            ).rowcount
        if checked:
            return self.record(tag, row, *checked)
        if not changed:
            return "待核实", "待核实，请在社区查看；未重复提交"
        for attempt in range(2):
            if not self.permitted(job, row):
                self.record(tag, row, "失败", "授权已变化，未提交")
                return "取消", "授权已变化，未提交"
            try:
                state, detail = await session.submit(role)
                if state not in ("成功", "已签", "失败"):
                    return "待核实", "待核实，请在社区查看；当天不会重复提交"
                return self.record(tag, row, state, detail)
            except AUTH_ERRORS:
                self.record(tag, row, "失败", "需重新授权或验证")
                raise
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                if attempt:
                    return self.record(tag, row, "失败", "未能连接社区")
                await asyncio.sleep(1)
            except Exception:  # noqa: BLE001 - never retry an ambiguous provider failure
                if self.permitted(job, row):
                    try:
                        check = await session.status(role)
                        if check:
                            return self.record(tag, row, *check)
                    except AUTH_ERRORS:
                        raise
                    except Exception:  # noqa: BLE001 - the original write is still uncertain
                        return "待核实", "待核实，请在社区查看；未重复提交"
                return "待核实", "待核实，请在社区查看；未重复提交"

    def result_text(self, job, *, expiry_only=False):
        # Resolve display ordinals at delivery time, never by rewriting rendered text.
        try:
            a = self.account(job.account["owner"], job.account["id"])
        except Notice:
            return "账号已解绑，未显示旧结果。"
        if a["generation"] != job.account["generation"]:
            return "授权已变化，请用 /社签 账号 核对。"
        lines = [heading(a)]
        if not expiry_only:
            active = {r["id"]: r for r in self.roles(a["id"])}
            if changes := self.changes(a["id"], job.previous):
                lines.append(changes)
            for rid, label, outcome in job.details:
                row = active.get(rid)
                name = f"R{row['num']} {row['label']}" if row else f"已失效 · {label}"
                lines.append(name + "\n" + outcome)
        if job.expired:
            lines.append(
                f"签到已暂停 · 需要重新授权或人工验证\n请先在官方 App 处理，再发 /社签 重登 A{a['num']}"
            )
        elif job.warning:
            lines.append(job.warning)
        return "\n".join(lines)

    async def run(self, job, refresh=False):
        a = job.account
        aid = a["id"]
        if not self.live(a):
            return "授权或绑定已变化，未执行。请用 /社签 账号 核对。"
        a = self.account(a["owner"], aid)
        name = heading(a)
        if not refresh and (not job.rows or PROVIDERS[a["channel"]].readonly):
            if PROVIDERS[a["channel"]].readonly:
                return f"{name}\n该社区只读，无已选可签到角色。"
            return f"{name}\n无已选可签到角色。查看角色：/社签 角色 A{a['num']}"
        if job.auto and not any(self.permitted(job, r) for r in job.rows):
            return name + "\n计划已取消。"
        if aid in self.busy:
            job.error = True
            return name + "\n账号有任务执行中，本次跳过，请稍后查看记录。"
        self.busy.add(aid)
        job.details.clear()
        job.rendered = True
        try:
            async with self.capacity:
                if job.auto:
                    if not any(self.permitted(job, r) for r in job.rows):
                        return "计划已变更，已取消。"
                    await self.pace()
                if not self.live(a):
                    return "绑定已变更。"
                if not refresh and not any(
                    self.permitted(job, row) for row in job.rows
                ):
                    return name + "\n任务已取消或过期。"
                job.previous = self.roles(aid)
                session, mapping = await self.discover(a)
                if refresh:
                    warning = self.changes(aid, job.previous)
                    return self.role_view(
                        self.account(a["owner"], aid),
                        message=("刷新完成，未触发签到。\n" + warning).rstrip(),
                    )
                for index, row in enumerate(job.rows):
                    if index:
                        await asyncio.sleep(
                            max(self.settings.interval, session.interval)
                        )
                    if not self.live(a):
                        return "绑定已变更，后续任务已停止。"
                    role = mapping.get(row["identity"])
                    if not role or not self.permitted(job, row):
                        state = "失效" if not role else "取消"
                        outcome = (
                            "本次同步未查到该角色，已从名单移除，未签到。"
                            if not role
                            else "选角、授权、计划或日期已变化，已跳过。"
                        )
                    else:
                        try:
                            state, outcome = await self.single(job, row, session, role)
                        except AUTH_ERRORS:
                            raise
                        except Exception:  # noqa: BLE001 - isolate third-party failures per role
                            state, outcome = (
                                "异常",
                                "状态未确认，请在社区核实。本地记录可能不完整。",
                            )
                    if state != "取消":
                        job.counts[state] += 1
                        if state not in ("成功", "已签"):
                            job.error = True
                    if state != "取消" or not job.auto:
                        label = role.label if role else row["label"]
                        job.details.append((row["id"], label, outcome))
        except AUTH_ERRORS:
            job.error = True
            if self.live(a):
                job.expired = True
                with self.db:
                    self.disable(aid, True)
        except Notice as exc:
            job.warning = str(exc)
        except Exception:  # noqa: BLE001 - never forward provider payloads
            job.error = True
            job.warning = (
                "本次操作未完成，无法确认结果。请先在社区核实签到状态，稍后再刷新角色。"
            )
        finally:
            self.busy.discard(aid)
        return self.result_text(job)

    async def command(self, owner, origin, args):
        op, *params = args
        if op in ("账号", "自动") and not params:
            return self.overview(owner, plans=op == "自动")
        if op == "设置" and not params:
            return self.settings.summary()
        if op == "记录":
            return self.history(owner, params)
        if op == "签到" and len(params) <= 2:
            accounts = (
                [self.resolve(owner, params[0])] if params else self.accounts(owner)
            )
            if not accounts:
                raise Notice("请先绑定社区账号。")
            jobs = [
                self.snapshot(a, params[1] if len(params) == 2 else None)
                for a in accounts
            ]
            replies = [await self.run(job) for job in jobs]
            return "\n\n".join(
                self.result_text(job) if job.rendered else reply
                for job, reply in zip(jobs, replies, strict=True)
            )
        if params and op in ("刷新", "角色", "选择", "添加", "移除", "自动"):
            a = self.resolve(owner, params[0])
            if op == "刷新" and len(params) == 1:
                return await self.run(Job(a, [], False, ""), refresh=True)
            if op == "角色" and len(params) == 1:
                return self.role_view(a)
            if op in ("选择", "添加", "移除"):
                return self.select(a, op, params[1:])
            if op == "自动":
                return self.auto(a, params[1:], origin)
        raise Notice("参数不正确，未执行。发送 /社签 查看用法。")
