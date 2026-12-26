import asyncio
import errno
import io
import json
import time
from collections import Counter, defaultdict

import qrcode
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Context, Star, StarTools
from astrbot.api.util import SessionFilter, session_waiter

from . import lan
from .engine import Engine
from .local_import import owner_key, pickup
from .providers import PROVIDERS, AuthError
from .providers.miyoushe_qr import QRFailure
from .settings import Settings
from .store import Notice, heading, local_stamp, now, short_date, timed

NAME = "astrbot_plugin_role_sign"
MERGE_TIMEOUT = 120
HELP = """📋 社区签到 · 仅限私聊

账号按本人绑定顺序从 A1 编号，每个账号的有效角色从 R1 编号。
解绑或角色失效后会补位，命令按最新编号执行。
多个角色编号用空格分隔，不要填写 UID。

【账号管理】
/社签 绑定 米游社 主号 — 别名可省略
/社签 账号 — 查看账号列表
/社签 角色 A1 — 查看角色和选中标记
/社签 刷新 A1 — 刷新角色信息
/社签 重登 A1 — 重新登录原账号
/社签 解绑 A1 — 解除本地绑定

米游社、森空岛用本人 App 扫码。
/社签 绑定 库街区 — 优先使用已导入的凭据
管理员可用局域网临时链接，最后一个请求结束后自动关闭网页服务。
/社签 证书 — 管理员核对局域网证书指纹
/社签 取消 — 取消本私聊的库街区网页绑定或重登请求
塔吉多需在部署机终端导入，仅支持角色查询。

【角色管理】
/社签 选择 A1 R1 R2 — 替换已选名单
/社签 添加 A1 R1 R2 — 追加角色
/社签 移除 A1 R1 R2 — 移除指定角色
/社签 清空 A1 — 清空名单并关闭定时

选择、添加、移除直接保存，无需确认。只签已选角色，新角色不会自动选中。
新账号首次选角默认开启定时，不会立即签到。

【手动签到】
/社签 签到 — 全部账号
/社签 签到 A1 — 指定账号
/社签 签到 A1 R1 — 指定已选角色

【自动签到】
/社签 自动 — 查看全部计划
/社签 自动 A1 — 查看计划详情
/社签 自动 A1 开 — 开启并使用默认时间
/社签 自动 A1 开 09:30 — 自定义时间
/社签 自动 A1 关 — 关闭自动签到
/社签 自动 全部 开 — 批量开启并替换为默认时间

同一账号的已选角色共用一个计划，均受总开关限制。
只想手动签到，可在选角前关闭定时。

【签到记录】
/社签 记录 — 今日本地记录
/社签 记录 A1 — 指定账号今日记录
/社签 记录 A1 昨天 — 昨日记录
/社签 记录 A1 7天 — 近 7 天汇总
/社签 记录 A1 2026-12-20 — 指定日期

【其他】
/社签 设置 — 查看全局设置
/社签 — 查看帮助
源码：https://github.com/lyyah2525/astrbot_plugin_role_sign
如无法访问或部署版本有修改，可向部署者免费索取对应源码。

仅清空、解绑、批量开启需在本私聊 60 秒内回复「确认」或「取消」。
请勿发送密码、验证码或登录凭据。
以上时间均为北京时间"""


def chunks(text):
    while len(text) > 1700:
        cut = text.rfind("\n", 0, 1700)
        if cut < 1:
            cut = 1700
        yield text[:cut]
        text = text[cut:].lstrip("\n")
    if text:
        yield text


def identity(event):
    return owner_key(event.get_platform_id(), event.get_sender_id())


class PrivateSession(SessionFilter):
    def filter(self, event):
        if (
            not event.is_private_chat()
            or not event.get_sender_id()
            or not event.get_platform_id()
        ):
            return "role-sign:no-private-session"
        return "role-sign:" + json.dumps(
            [identity(event), str(event.unified_msg_origin)]
        )


def qr_bytes(link):
    buf = io.BytesIO()
    qrcode.make(link, box_size=7, border=4).save(buf, format="PNG")
    return buf.getvalue()


class RoleSign(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.settings = Settings.load(config)
        self.jobs = set()
        self.handlers = set()
        self.logins = {}
        self.portal = lan.Portal(
            self.settings.lan_ip, self.settings.lan_port, self.expire_web
        )
        self.waiting = set()
        self.engine = None

    async def initialize(self):
        if self.engine is not None:
            return
        if self.settings.errors:
            self.logger.warning(
                "配置项无效：%s。请在插件配置中修正。用 /社签 设置 查看实际采用的值。",
                ", ".join(self.settings.errors),
            )
        self.engine = Engine(StarTools.get_data_dir(NAME), self.settings)
        try:
            await self.portal.prepare(self.engine.folder)
        except Exception as exc:  # noqa: BLE001 - optional TLS must not disable sign-in
            self.logger.warning(
                "局域网绑定证书准备失败，请检查配置及文件权限：%s", type(exc).__name__
            )
        self.dispatch(self.engine.queued(now(), startup=True))
        self.spawn(self.scheduler())

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.jobs.add(task)
        task.add_done_callback(self.completed)
        return task

    def completed(self, task):
        self.jobs.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            self.logger.warning("后台任务异常：%s", type(error).__name__)

    async def terminate(self):
        if self.engine is None:
            return
        self.engine.closed = True
        self.logins.clear()
        await self.portal.stop()
        tasks = (self.jobs | self.handlers) - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.engine.db.close()
        self.engine = None

    async def scheduler(self):
        while True:
            try:
                self.dispatch(self.engine.queued(now()))
            except Exception as exc:  # noqa: BLE001 - log only the error class at the bot boundary
                self.logger.warning("排程读取失败：%s", type(exc).__name__)
            await asyncio.sleep(10)

    def dispatch(self, jobs):
        groups = defaultdict(list)
        for job in jobs:
            a = job.account
            # owner includes the platform instance. Never pool different DM targets.
            groups[a["owner"], a["origin"], job.stamp].append(job)
        for group in groups.values():
            if self.settings.merge and len(group) > 1:
                self.spawn(self.batch(group))
            else:
                for job in group:
                    self.spawn(self.automatic(job))

    async def batch(self, group):
        pending = {self.spawn(self.automatic(job, collect=True)) for job in group}
        done, pending = await asyncio.wait(pending, timeout=MERGE_TIMEOUT)
        await self.notify([task.result() for task in done if not task.cancelled()])
        while pending:
            done, pending = await asyncio.wait(
                pending, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                if not task.cancelled():
                    await self.notify([task.result()])

    async def automatic(self, job, collect=False):
        try:
            result = await self.engine.run(job)
            if job.stamp:
                self.engine.finish(job)
            if not job.notifiable(self.settings):
                return None
            if collect:
                return job, result
            await self.notify([(job, result)])
        except Exception as exc:  # noqa: BLE001 - never expose upstream data
            self.logger.warning("自动任务异常：%s", type(exc).__name__)
        return None

    def current_target(self, job):
        a = job.account
        try:
            current = self.engine.account(a["owner"], a["id"])
        except Notice:
            return False
        return (
            current["generation"] == a["generation"]
            and current["origin"] == a["origin"]
        )

    async def notify(self, items):
        visible = [item for item in items if item and self.current_target(item[0])]
        if not visible:
            return
        visible.sort(key=lambda item: item[0].account["id"])
        first = visible[0][0]
        origin = first.account["origin"]
        totals = Counter()
        for job, _ in visible:
            if (job.account["owner"], job.account["origin"], job.stamp) != (
                first.account["owner"],
                origin,
                first.stamp,
            ):
                return
            if self.settings.policy != "关闭":
                totals.update(job.counts)
        when = local_stamp(first.stamp) if first.stamp else short_date(first.day)

        def render(job, text):
            if job.rendered:
                return self.engine.result_text(
                    job, expiry_only=job.expired and self.settings.policy == "关闭"
                )
            a = self.engine.account(job.account["owner"], job.account["id"])
            if job.error:
                return heading(a) + "\n该账号正在执行任务，本次跳过。"
            return text

        def snapshot():
            return [
                (
                    self.engine.account(j.account["owner"], j.account["id"])["num"],
                    tuple(r["id"] for r in self.engine.roles(j.account["id"])),
                )
                for j, _ in visible
            ]

        displayed = snapshot()
        lines = [
            "⏰ 自动签到 · 计划时间 " + when,
            *(render(job, text) for job, text in visible),
        ]
        if len(visible) > 1 and self.settings.policy != "关闭":
            lines.append(
                f"本条汇总：{len(visible)} 个账号 · 异常账号 {sum(job.error for job, _ in visible)}"
                + (
                    "\n" + " · ".join(f"{k} {v}" for k, v in totals.items())
                    if totals
                    else ""
                )
            )
        try:
            for part in chunks(timed("\n\n".join(lines), dates=True)):
                if (
                    not all(self.current_target(job) for job, _ in visible)
                    or displayed != snapshot()
                ):
                    return
                sent = await self.context.send_message(
                    origin, MessageChain().message(part)
                )
                if sent is False:
                    self.logger.warning("当前平台未送达，请查看签到记录。")
                    return
        except Exception as exc:  # noqa: BLE001 - notification failure never repeats a sign request
            self.logger.warning("通知异常：%s", type(exc).__name__)

    @staticmethod
    def terminal_hint(owner, channel):
        platform, sender = json.loads(owner)
        return (
            f"{channel} · 终端导入请在可信部署机运行 local_import.py\n"
            f"平台实例 ID：{platform}\n发送者 ID：{sender}\n"
            "导入后 5 分钟内重发原绑定或重登命令。不要把凭据发到聊天。"
        )

    def expire_web(self, key, pending):
        if self.portal.pending.get(key) is not pending:
            return
        self.portal.remove(key, pending)
        if self.logins.get(key) is pending.login:
            self.logins.pop(key, None)
        if pending.task and not pending.task.done():
            pending.task.cancel()

    async def cancel_web(self, owner, origin):
        key = (owner, "库街区")
        pending = self.portal.pending.get(key)
        if pending is None or pending.origin != origin:
            return "本私聊没有待处理的库街区网页请求。"
        self.expire_web(key, pending)
        if pending.task:
            await asyncio.gather(pending.task, return_exceptions=True)
        await self.portal.wait_idle()
        return "已取消库街区网页请求，已完成的绑定不会撤回。\n\n" + self.terminal_hint(
            *key
        )

    async def start_web(self, event, key, origin, alias, old, token):
        if not self.settings.lan_ip:
            raise Notice(
                "请在插件配置的「局域网绑定」填写宿主机局域网 IPv4 并保存。也可改用终端。\n"
                + self.terminal_hint(*key)
            )
        if len(self.portal.pending) >= 8:
            raise Notice("网页请求过多，请稍后重试。")
        owner, channel = key

        def valid():
            if (
                not self.engine
                or self.engine.closed
                or self.logins.get(key) is not token
                or self.portal.pending.get(key) is not pending
                or time.monotonic() >= pending.deadline
            ):
                return False
            if old is not None:
                try:
                    current = self.engine.account(owner, old["id"])
                except Notice:
                    return False
                return (
                    current["num"] == old["num"]
                    and current["version"] == old["version"]
                    and current["generation"] == old["generation"]
                )
            return True

        async def verify(raw):
            try:
                if not valid():
                    return
                try:
                    result = await self.engine.bind_raw(
                        owner, origin, channel, alias, raw, old, valid
                    )
                except Notice as exc:
                    result = str(exc)
                except Exception as exc:  # noqa: BLE001 - don't expose credential or upstream data
                    self.logger.warning("库街区网页校验异常：%s", type(exc).__name__)
                    result = (
                        "库街区授权校验未完成，请先用 /社签 账号 核对，再检查授权。"
                    )
                # A successful re-login changes the account generation itself.
                if self.logins.get(key) is not token or self.engine.closed:
                    return
                self.portal.remove(key, pending)
                for part in chunks(result):
                    if self.engine.closed or self.logins.get(key) is not token:
                        break
                    if (
                        await self.context.send_message(
                            origin, MessageChain().message(part)
                        )
                        is False
                    ):
                        break
            finally:
                self.portal.remove(key, pending)
                if self.logins.get(key) is token:
                    self.logins.pop(key, None)

        action = "绑定新账号" if old is None else f"重登 A{old['num']}"
        pending = lan.Pending(
            origin, action, token, valid, lambda raw: self.spawn(verify(raw))
        )
        try:
            link = await self.portal.issue(self.engine.folder, key, pending)
        except Exception as exc:  # noqa: BLE001 - expose only an actionable category
            self.logger.warning("局域网绑定启动失败：%s", type(exc).__name__)
            port = self.settings.lan_port
            if isinstance(exc, OSError) and exc.errno == errno.EADDRINUSE:
                msg = f"端口 {port} 已被占用，未启动网页绑定。请检查 OneBot 等服务，或改用其他已映射的空闲端口。"
            else:
                msg = f"无法启动局域网绑定，请检查端口 {port}、证书和目录权限。"
            raise Notice(msg + "也可改用终端。\n" + self.terminal_hint(*key)) from None
        if not link:
            return
        try:
            await event.send(
                event.plain_result(
                    f"库街区 · {action} · 5 分钟内有效\n"
                    f"用同一局域网的手机或电脑打开：\n{link}\n\n"
                    f"配对码：{pending.code}\n"
                    "只在可信网页输入凭据。不要转发链接或配对码。\n"
                    "首次使用先发 /社签 证书 核对指纹；有证书警告请停止。\n"
                    "取消或改用终端：/社签 取消"
                )
            )
        except BaseException:
            self.expire_web(key, pending)
            raise

    async def authorize(self, event, owner, origin, args):
        old = None
        if args[0] == "重登" and len(args) == 2:
            old = self.engine.resolve(owner, args[1])
            channel, alias = old["channel"], old["alias"]
            if old["id"] in self.engine.busy:
                raise Notice("该账号正在执行任务，请稍后再重登。")
        elif args[0] == "绑定" and len(args) in (2, 3) and args[1] in PROVIDERS:
            channel = args[1]
            alias = args[2] if len(args) == 3 else ""
            if len(alias) > 20:
                raise Notice("账号别名请限制在 20 字以内。")
        else:
            raise Notice(
                "用法：/社签 绑定 米游社 主号，或 /社签 重登 A1。支持："
                + "、".join(PROVIDERS)
            )
        key = (owner, channel)
        if key in self.portal.pending:
            if self.portal.pending[key].origin == origin:
                raise Notice(
                    "已有库街区网页请求，请先完成或发送 /社签 取消，再重新发起。"
                )
            raise Notice("已有库街区授权请求，请回原私聊处理。")
        if channel == "库街区" and key in self.logins:
            raise Notice("正在验证库街区账号，请等待结果。")
        token = object()
        self.logins[key] = token
        deadline = time.monotonic() + 180

        def valid():
            return (
                self.logins.get(key) is token
                and time.monotonic() < deadline
                and (old is None or self.engine.matches(old))
            )

        provider = PROVIDERS[channel]
        stage = "创建二维码" if provider.qr else "本地导入"
        try:
            if provider.qr:
                data = await provider.create()
                if not data.get("qr_url") or not data.get("ticket"):
                    raise Notice("创建二维码失败，请稍后重试。")
                if not valid():
                    return "编号或授权已变化，请核对账号后重新发起。"
                stage = "发送二维码"
                image = await asyncio.to_thread(qr_bytes, data["qr_url"])
                if not valid():
                    return "编号或授权已变化，请重新发起。"
                await event.send(
                    event.chain_result(
                        [
                            Plain(
                                f"{channel} · 3 分钟内用本人 App 扫码\n核对登录提示，切勿转发。只用最新二维码。\n授权不会立即签到。"
                            ),
                            Image.fromBytes(image),
                        ]
                    )
                )
                stage = "扫码查询"
                while valid():
                    await asyncio.sleep(3)
                    if not valid():
                        break
                    raw = await provider.poll(data["ticket"], data["device"])
                    if raw:
                        break
                if not valid():
                    return "二维码过期、编号变化或已被取代，请核对账号后重新发起。"
            else:
                raw = pickup(self.engine.folder, self.engine.box, owner, channel)
                if raw is None:
                    if channel == "库街区" and event.is_admin():
                        return await self.start_web(
                            event, key, origin, alias, old, token
                        )
                    hint = self.terminal_hint(owner, channel)
                    if channel == "库街区":
                        hint = "网页绑定仅限 AstrBot 管理员。\n" + hint
                    raise Notice(hint)
            stage = "校验与保存账号"
            return await self.engine.bind_raw(
                owner, origin, channel, alias, raw, old, valid
            )
        except QRFailure as exc:
            if not valid():
                return None
            self.logger.warning("米游社扫码授权：%s", exc.diagnostic)
            raise Notice(f"米游社 [{exc.diagnostic}] {exc.reasons[exc.code]}") from None
        except AuthError:
            if channel == "米游社":
                raise Notice("米游社 [M08] 登录信息不一致，未覆盖原绑定。") from None
            raise Notice(f"{channel}：{stage}未通过，请重新授权。") from None
        except Notice:
            raise
        except Exception as exc:  # noqa: BLE001 - log only the error class at the bot boundary
            self.logger.warning(
                "社区授权未完成：%s / %s / %s", channel, stage, type(exc).__name__
            )
            raise Notice(
                f"{channel}：{stage}失败。请查看插件日志中的异常类型，不要发送凭据。"
            ) from None
        finally:
            # Web flows transfer ownership of this login to the background task.
            if key not in self.portal.pending and self.logins.get(key) is token:
                self.logins.pop(key)

    async def confirm(self, event, owner, op, account):
        if op not in ("清空", "解绑", "批量默认"):
            raise Notice("无效操作。")
        if owner in self.waiting:
            raise Notice("已有待确认操作，请先取消或等待超时。")
        bulk = op == "批量默认"
        if bulk:
            fingerprint, ids, prompt = self.engine.preview(owner)
            if not ids:
                return timed(prompt)
        else:
            desc = (
                "解绑后删除本地凭据、角色和关联记录，不注销社区账号。保留今天的防重复标记。"
                if op == "解绑"
                else "清空已选名单并关闭定时，保留绑定、角色和记录。重新选角后仍需手动开启。"
            )
            labels = "\n".join(
                f"R{r['num']} {r['label']}" for r in self.engine.roles(account["id"])
            )
            prompt = f"{self.engine.describe(account)}\n{labels}\n\n确认{op}？{desc}已发出的请求无法撤回。"
        self.waiting.add(owner)
        expected = PrivateSession().filter(event)
        result = "操作已取消。"

        @session_waiter(timeout=60, record_history_chains=False)
        async def reply(ctrl, incoming):
            nonlocal result
            if PrivateSession().filter(incoming) != expected:
                return
            ctrl.stop()
            msg = incoming.get_message_str().strip()
            if msg == "确认" and time.monotonic() <= deadline:
                try:
                    if not self.engine or self.engine.closed:
                        return
                    if bulk:
                        result = self.engine.restore_defaults(
                            owner, str(event.unified_msg_origin), fingerprint
                        )
                    else:
                        result = self.engine.destructive(account, op)
                        for key, pending in list(self.portal.pending.items()):
                            if key[0] == owner and not pending.valid():
                                self.expire_web(key, pending)
                except Notice as exc:
                    result = str(exc)
            elif msg != "取消":
                result = "操作已取消；若要执行其他命令，请重新发送。"

        try:
            prompt += "\n\n等待期间原设置仍有效。60 秒内在本私聊直接回复「确认」或「取消」，其他回复或超时均取消。"
            for part in chunks(timed(prompt)):
                await event.send(event.plain_result(part))
            deadline = time.monotonic() + 60
            try:
                await reply(event, session_filter=PrivateSession())
            except TimeoutError:
                return "等待超时，未修改。"
            return result
        finally:
            self.waiting.discard(owner)

    @filter.command("社签")
    async def command(self, event: AstrMessageEvent):
        """社区账号、角色选择与签到。"""
        event.stop_event()
        if not event.is_private_chat():
            await event.send(
                event.plain_result("请私聊发送 /社签，勿在群内发送账号、二维码或凭据。")
            )
            return
        if (
            not event.get_platform_id()
            or not event.get_sender_id()
            or not event.unified_msg_origin
        ):
            await event.send(event.plain_result("无法核实私聊身份，未执行。"))
            return
        owner = identity(event)
        origin = str(event.unified_msg_origin)
        args = event.get_message_str().strip().split()[1:]
        task = asyncio.current_task()
        self.handlers.add(task)
        try:
            note = self.engine.migration_note(owner)
            if note:
                await event.send(event.plain_result(note))
                with self.engine.db:
                    self.engine.db.execute(
                        "UPDATE numbering SET notice=0 WHERE scope=?",
                        (self.engine.scope(owner),),
                    )
            if not args or args == ["帮助"]:
                result = HELP
            elif args == ["证书"] and event.is_admin():
                if not self.portal.fingerprint:
                    raise Notice("请检查局域网 IPv4、证书及目录权限，保存配置后重试。")
                result = (
                    f"局域网绑定 · {self.portal.origin}\n"
                    "只在绑定或重登时开放，请使用当次私聊链接。\n"
                    f"从部署机插件数据目录取 lan-{self.portal.host}/trust.cer。仅信任本人部署且指纹一致的证书。\n"
                    f"SHA-256：{self.portal.fingerprint}\n请勿复制或分享私钥。"
                )
            elif args == ["取消"]:
                result = await self.cancel_web(owner, origin)
            elif args[0] in ("绑定", "重登"):
                result = await self.authorize(event, owner, origin, args)
            elif args in (["自动", "全部", "开"], ["自动", "全部", "默认"]):
                result = await self.confirm(event, owner, "批量默认", None)
            elif args[0] in ("清空", "解绑") and len(args) == 2:
                account = self.engine.resolve(owner, args[1])
                result = await self.confirm(event, owner, args[0], account)
            else:
                result = await self.engine.command(owner, origin, args)
        except Notice as exc:
            result = str(exc)
        except Exception as exc:  # noqa: BLE001 - log only the error class at the bot boundary
            self.logger.warning("社区操作异常：%s", type(exc).__name__)
            result = "无法确认操作结果。请先用 /社签 账号 和 /社签 记录 核对；若涉及签到，请同时到社区核实。"
        finally:
            self.handlers.discard(task)
        if result:
            for part in chunks(result):
                await event.send(event.plain_result(part))
