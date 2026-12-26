"""Small SQLite transactions; never keep a transaction open across network I/O."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet

from .providers import PROVIDERS, UTC8, role_label, safe
from .settings import Settings, valid_time


class Notice(Exception):
    """Only our own user-facing messages may cross the bot boundary."""


def now():
    return datetime.now(UTC8)


def heading(a):
    return f"A{a['num']} · {a['channel']}" + (f" · {a['alias']}" if a["alias"] else "")


def short_date(value):
    # Older cached sync times have no year. Never invent one for them.
    return value[5:] if value.startswith(f"{now().year}-") else value


def local_stamp(stamp):
    return short_date(datetime.fromtimestamp(stamp, UTC8).strftime("%Y-%m-%d %H:%M"))


def timed(text, *, dates=False):
    if dates or re.search(r"[0-9]{2}:[0-9]{2}", text):
        return text.rstrip() + "\n\n以上时间均为北京时间"
    return text


def outcome_text(state, detail):
    if state in ("成功", "已签"):
        detail = re.sub(r"[xX](?=[0-9]+(?:$|[、,，;；\s]))", "×", detail)
    return f"{state} · {detail}" if detail else state


def next_time(hm, at):
    hour, minute = map(int, hm.split(":"))
    start = at.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return start if start > at else start + timedelta(days=1)


def number(text, prefix):
    if not re.fullmatch(prefix + "[1-9][0-9]{0,14}", text.upper()):
        raise Notice("编号格式错误，请检查账号或角色编号。")
    return int(text[1:])


def seal_key(folder: Path):
    path = folder / "secret.key"
    configured = os.environ.get("ROLE_SIGN_KEY")
    if configured:
        return configured.encode("ascii")
    if not path.exists() and not (folder / "roles.db").exists():
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as f:
            f.write(Fernet.generate_key())
    return path.read_bytes().strip()


class Store:
    def __init__(self, folder, settings=None):
        self.settings = settings or Settings()
        self.folder = Path(folder)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            self.folder.chmod(0o700)
        self.key = seal_key(self.folder)
        self.box = Fernet(self.key)
        self.db = sqlite3.connect(self.folder / "roles.db", timeout=1)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA foreign_keys=ON;
        PRAGMA secure_delete=ON;
        CREATE TABLE IF NOT EXISTS meta(check_key BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS accounts(
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, channel TEXT NOT NULL,
            subject TEXT UNIQUE NOT NULL, alias TEXT NOT NULL, credential BLOB NOT NULL,
            origin TEXT NOT NULL, active INTEGER DEFAULT 1, sync TEXT DEFAULT '',
            hm TEXT DEFAULT '', due INTEGER DEFAULT 0, version INTEGER DEFAULT 0,
            generation INTEGER DEFAULT 0, plan INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS user_idx ON accounts(owner);
        CREATE TABLE IF NOT EXISTS roles(
            id INTEGER PRIMARY KEY AUTOINCREMENT, account INTEGER REFERENCES accounts ON DELETE CASCADE,
            identity TEXT NOT NULL, label TEXT NOT NULL, valid INTEGER DEFAULT 1,
            epoch INTEGER DEFAULT 0, UNIQUE(account,identity));
        CREATE TABLE IF NOT EXISTS choices(role INTEGER PRIMARY KEY REFERENCES roles ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS ledger(
            tag TEXT PRIMARY KEY, day TEXT NOT NULL, role INTEGER REFERENCES roles ON DELETE SET NULL,
            state TEXT NOT NULL, detail TEXT DEFAULT '');
        CREATE INDEX IF NOT EXISTS day_idx ON ledger(day);
        """)
        with self.db:
            row = self.one("SELECT check_key FROM meta")
            if row:
                self.box.decrypt(row[0])
            else:
                self.db.execute(
                    "INSERT INTO meta VALUES (?)", (self.box.encrypt(b"role-sign"),)
                )

        try:
            self._upgrade()
        except BaseException:
            self.db.close()
            raise

    def _upgrade(self):
        # DDL and preference migration must succeed together. Old due=0 is
        # ambiguous: never infer permission from a leftover clock value.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            columns = {
                r["name"] for r in self.db.execute("PRAGMA table_info(accounts)")
            }
            if "mode" not in columns:
                for spec in (
                    "mode TEXT NOT NULL DEFAULT 'follow'",
                    "custom_hm TEXT NOT NULL DEFAULT ''",
                    "off_reason TEXT NOT NULL DEFAULT ''",
                ):
                    self.db.execute("ALTER TABLE accounts ADD COLUMN " + spec)
                self.db.execute(
                    "UPDATE accounts SET mode='off',off_reason='旧版保留关闭'"
                )
                self.db.execute(
                    "UPDATE accounts SET mode='custom',custom_hm=hm,off_reason='' WHERE active=1 AND due>0"
                )
                for r in self.db.execute(
                    "SELECT id,identity,label FROM roles"
                ).fetchall():
                    uid = json.loads(r["identity"])[2]
                    title = r["label"].rsplit(" · ****", 1)[0]
                    self.db.execute(
                        "UPDATE roles SET label=? WHERE id=?",
                        (role_label(title, uid), r["id"]),
                    )
            # A scheduled tick can be several seconds late. Only include roles
            # selected strictly before its original deadline, not poll time.
            if not any(
                r["name"] == "chosen_at"
                for r in self.db.execute("PRAGMA table_info(choices)")
            ):
                self.db.execute(
                    "ALTER TABLE choices ADD COLUMN chosen_at INTEGER NOT NULL DEFAULT 0"
                )
            # The legacy 'on' mode now means exactly the same as 'follow'.
            # Keep plans and frozen jobs intact if the effective time is unchanged.
            self.db.execute("UPDATE accounts SET mode='follow' WHERE mode='on'")
            # v1.1 stored removal as off, even when the user had previously
            # switched off. Do not infer consent from this ambiguous old state.
            self.db.execute("""UPDATE accounts SET off_reason='旧版移除后保留关闭'
                WHERE mode='off' AND off_reason='已移除全部角色'""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS scheduled(
                account INTEGER PRIMARY KEY REFERENCES accounts ON DELETE CASCADE,
                stamp INTEGER NOT NULL, plan INTEGER NOT NULL, generation INTEGER NOT NULL, members TEXT NOT NULL)""")
            # Public ordinals are projections. Never rewrite FK targets or job snapshots.
            # Keep the v1.5.0 schema compatible. Legacy check_num/high values are inert;
            # only position and the one-time informational notice are still used.
            if "check_num" not in columns:
                self.db.execute(
                    "ALTER TABLE accounts ADD COLUMN check_num INTEGER NOT NULL DEFAULT 0"
                )
                self.db.execute(
                    "ALTER TABLE roles ADD COLUMN check_num INTEGER NOT NULL DEFAULT 0"
                )
                self.db.execute(
                    "ALTER TABLE roles ADD COLUMN position INTEGER NOT NULL DEFAULT 0"
                )
                self.db.execute("UPDATE roles SET position=id")
                self.db.execute(
                    "CREATE INDEX role_order ON roles(account,valid,position,id)"
                )
                self.db.execute(
                    "CREATE TABLE numbering(scope TEXT PRIMARY KEY, high INTEGER NOT NULL, notice INTEGER NOT NULL DEFAULT 0)"
                )
                for row in self.db.execute(
                    "SELECT DISTINCT owner FROM accounts"
                ).fetchall():
                    self.db.execute(
                        "INSERT INTO numbering(scope,high,notice) VALUES(?,0,1)",
                        (self.scope(row[0]),),
                    )
            for a in self.db.execute("SELECT * FROM accounts").fetchall():
                self.replan(a["id"])

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def tag(self, *fields):
        return hmac.new(
            self.key, json.dumps(fields).encode(), hashlib.sha256
        ).hexdigest()

    def scope(self, owner):
        return self.tag("numbering", owner)

    def migration_note(self, owner):
        row = self.one("SELECT notice FROM numbering WHERE scope=?", self.scope(owner))
        if not row or not row[0]:
            return ""
        return (
            "编号已更新：账号按绑定顺序从 A1 排列，每个账号的角色从 R1 排列。"
            "绑定、有效选角和计划已保留。命令按最新编号执行，可用 /社签 账号 和 /社签 角色 A编号 查看。"
        )

    def accounts(self, owner):
        return list(
            self.db.execute(
                "SELECT *,row_number() OVER(ORDER BY id) AS num FROM accounts WHERE owner=? ORDER BY id",
                (owner,),
            )
        )

    def account(self, owner, aid):
        # Internal lookup. Only resolve() may convert a public A number.
        result = self.one(
            "SELECT a.*,(SELECT count(*) FROM accounts x WHERE x.owner=a.owner AND x.id<=a.id) AS num FROM accounts a WHERE owner=? AND id=?",
            owner,
            aid,
        )
        if not result:
            raise Notice("找不到该账号，请用 /社签 账号 查看本人绑定。")
        return result

    def resolve(self, owner, text):
        index = number(text, "A") - 1
        rows = self.accounts(owner)
        if index >= len(rows):
            raise Notice("找不到该账号，请用 /社签 账号 查看本人绑定。")
        return rows[index]

    def matches(self, a):
        try:
            current = self.account(a["owner"], a["id"])
        except Notice:
            return False
        return all(current[k] == a[k] for k in ("num", "generation", "version"))

    def targets(self, a, values):
        roles = {r["num"]: r for r in self.roles(a["id"])}
        numbers = {number(v, "R") for v in values}
        if not numbers or not numbers <= roles.keys():
            raise Notice(f"名单未改。请检查角色编号及所属账号：/社签 角色 A{a['num']}")
        return [roles[n] for n in sorted(numbers)]

    def bind(self, owner, origin, channel, alias, session, old=None):
        subject = self.tag(channel, session.uid)
        secret = self.box.encrypt(session.raw.encode())
        with nullcontext() if self.db.in_transaction else self.db:
            if old is not None:
                a = self.account(owner, old["id"])
                if (
                    not self.matches(old)
                    or a["subject"] != subject
                    or a["channel"] != channel
                ):
                    raise Notice("登录账号不一致或授权已更新，未覆盖原绑定。")
                self.db.execute(
                    'UPDATE accounts SET credential=?,origin=?,active=1,sync="",generation=generation+1,version=version+1 WHERE id=?',
                    (secret, origin, a["id"]),
                )
                return a["id"]
            try:
                return self.db.execute(
                    "INSERT INTO accounts(owner,origin,channel,subject,alias,credential) VALUES(?,?,?,?,?,?)",
                    (owner, origin, channel, subject, safe(alias), secret),
                ).lastrowid
            except sqlite3.IntegrityError as exc:
                raise Notice(
                    "该账号不能重复绑定。若已在本人账号中，请使用 /社签 重登 A编号。"
                ) from exc

    def roles(self, aid, selected=False):
        # Filter selected rows only AFTER numbering the full valid roster.
        rows = self.db.execute(
            """SELECT r.*, c.role IS NOT NULL AS chosen, c.chosen_at,
           row_number() OVER(ORDER BY r.position,r.id) AS num FROM roles r
           LEFT JOIN choices c ON r.id=c.role WHERE r.account=? AND r.valid=1 ORDER BY r.position,r.id""",
            (aid,),
        )
        return [r for r in rows if not selected or r["chosen"]]

    def changes(self, aid, previous):
        if not previous:
            return ""
        current = {r["id"]: r for r in self.roles(aid)}
        lines = []
        for r in previous:
            new = current.get(r["id"])
            if not new:
                lines.append(f"原 R{r['num']} 已失效 · {r['label']}")
            elif new["num"] != r["num"]:
                lines.append(f"R{r['num']} → R{new['num']} · {new['label']}")
        return (
            "角色编号已更新，请以最新列表为准：\n" + "\n".join(lines) if lines else ""
        )

    def sync(self, a, roles):
        current = self.account(a["owner"], a["id"])
        if a["generation"] != current["generation"]:
            raise Notice("登录已变更，请重新刷新。")
        aid = a["id"]
        previous = self.roles(aid)
        with nullcontext() if self.db.in_transaction else self.db:
            for row in previous:
                if row["identity"] not in roles:
                    self.db.execute("DELETE FROM choices WHERE role=?", (row["id"],))
                    self.db.execute(
                        "UPDATE roles SET valid=0,epoch=epoch+1 WHERE id=?",
                        (row["id"],),
                    )
            rank = self.one(
                "SELECT coalesce(max(position),0) FROM roles WHERE account=?", aid
            )[0]
            for role in roles.values():
                row = self.one(
                    "SELECT id,valid FROM roles WHERE account=? AND identity=?",
                    aid,
                    role.key,
                )
                if row and row["valid"]:
                    self.db.execute(
                        "UPDATE roles SET label=? WHERE id=?", (role.label, row["id"])
                    )
                    continue
                rank += 1
                if row:
                    self.db.execute(
                        "UPDATE roles SET label=?,valid=1,position=? WHERE id=?",
                        (role.label, rank, row["id"]),
                    )
                else:
                    self.db.execute(
                        "INSERT INTO roles(account,identity,label,position) VALUES(?,?,?,?)",
                        (aid, role.key, role.label, rank),
                    )
            changed = set(roles) != {r["identity"] for r in previous}
            self.db.execute(
                "UPDATE accounts SET sync=?,version=version+? WHERE id=?",
                (now().strftime("%Y-%m-%d %H:%M"), int(changed), aid),
            )
            if any(r["chosen"] for r in previous) and not self.roles(aid, True):
                if current["mode"] != "off":
                    self.disable(aid, reason="角色已失效")
                else:
                    self.replan(aid, force=True)
            elif not current["sync"]:
                self.replan(aid, force=True)

    def disable(self, aid, expired=False, reason="手动关闭"):
        if expired:
            self.db.execute("UPDATE accounts SET active=0 WHERE id=?", (aid,))
        else:
            self.db.execute(
                "UPDATE accounts SET mode='off',off_reason=? WHERE id=?", (reason, aid)
            )
        self.replan(aid, force=True)

    def eligible(self, a):
        return bool(
            a["active"]
            and a["sync"]
            and not PROVIDERS[a["channel"]].readonly
            and self.roles(a["id"], True)
        )

    def effective(self, a, mode=None):
        s = self.settings
        mode = mode or a["mode"]
        if PROVIDERS[a["channel"]].readonly:
            return "", "暂不支持"
        if not a["active"]:
            return "", "已暂停 · 需要重登"
        if mode == "off":
            return "", "已关闭"
        if not a["sync"]:
            return "", "已暂停 · 等待同步"
        if not self.roles(a["id"], True):
            return "", "等待选角"
        if mode not in ("follow", "custom"):
            return "", "已关闭 · 设置无效"
        if not s.master:
            return "", "已暂停 · 总开关关闭"
        clock = a["custom_hm"] if mode == "custom" else s.clock
        if not valid_time(clock):
            return "", "已暂停 · 时间无效"
        source = "自定义" if mode == "custom" else "默认"
        return clock, f"每天 {clock} · {source}"

    def replan(self, aid, force=False):
        a = self.one("SELECT * FROM accounts WHERE id=?", aid)
        hm, _ = self.effective(a)
        if not force and hm == a["hm"] and bool(hm) == bool(a["due"]):
            return
        due = int(next_time(hm, now()).timestamp()) if hm else 0
        self.db.execute(
            "UPDATE accounts SET hm=?,due=?,plan=plan+1,version=version+1 WHERE id=?",
            (hm, due, aid),
        )
        self.db.execute("DELETE FROM scheduled WHERE account=?", (aid,))

    def set_mode(self, aid, mode, origin, custom=""):
        self.db.execute(
            "UPDATE accounts SET mode=?,custom_hm=?,off_reason='',origin=? WHERE id=?",
            (mode, custom, origin, aid),
        )
        self.replan(aid, force=True)

    def auto(self, a, args, origin):
        if not args:
            return self.plan_detail(a)
        with self.db:
            if args == ["关"]:
                self.disable(a["id"])
                if PROVIDERS[a["channel"]].readonly:
                    return f"A{a['num']} 所属社区只读，不支持手动或自动签到。"
                return f"{heading(a)}\n自动签到：已关闭\n保留选角，重新选角不会开启。已发出的请求无法撤回。"
            if args in (["默认"], ["开"]):
                mode = "follow"
            elif len(args) == 2 and args[0] == "开" and valid_time(args[1]):
                mode = "custom"
            else:
                raise Notice(
                    f"未修改。请在 /社签 自动 A{a['num']} 后填写「开」「开 09:30」或「关」。\n时间格式：HH:MM，使用北京时间。"
                )
            if not self.eligible(a):
                if PROVIDERS[a["channel"]].readonly:
                    raise Notice("该社区只支持查询角色，不支持自动签到。")
                if not a["active"]:
                    raise Notice(f"未修改，请先重登原账号：/社签 重登 A{a['num']}")
                if not a["sync"]:
                    raise Notice(f"未修改，请先同步角色：/社签 刷新 A{a['num']}")
                raise Notice(
                    f"未修改。请先选择要签到的角色。查看角色编号：/社签 角色 A{a['num']}"
                )
            self.set_mode(a["id"], mode, origin, args[1] if mode == "custom" else "")
        return self.plan_detail(self.account(a["owner"], a["id"]), saved=True)

    def schedule(self, a, *, plan=False):
        hm, state = self.effective(a)
        lines = [("签到时间：" if plan and hm else "自动签到：") + state]
        if hm and a["due"]:
            lines.append("下次签到：" + local_stamp(a["due"]))
        return "\n".join(lines)

    def plan_detail(self, a, *, saved=False):
        aid = a["id"]
        roles = self.roles(aid)
        chosen = sum(r["chosen"] for r in roles)
        hm, state = self.effective(a)
        lines = ["⏰ " + heading(a)]
        if saved:
            lines.append("设置已保存，未触发签到。")
        lines.extend(["", "自动签到：" + ("已开启" if hm else state)])
        readonly = PROVIDERS[a["channel"]].readonly
        custom = a["mode"] == "custom"
        clock = a["custom_hm"] if custom else self.settings.clock
        if not readonly and a["mode"] in ("custom", "follow"):
            if valid_time(clock):
                lines.append(("签到时间：每天 " if hm else "计划时间：每天 ") + clock)
            else:
                lines.append("计划时间：无效")
            lines.append("时间来源：" + ("自定义" if custom else "全局默认"))
        lines.append(f"已选角色：{chosen}/{len(roles)}")
        if hm and a["due"]:
            lines.append("下次签到：" + local_stamp(a["due"]))
        if readonly:
            lines.append("该社区只支持角色查询。")
        elif a["mode"] == "off":
            reason = {
                "旧版保留关闭": "沿用旧版关闭状态",
                "旧版移除后保留关闭": "沿用旧版关闭状态",
                "角色已失效": "此前已选角色全部失效",
                "已清空名单": "已确认清空名单",
            }.get(a["off_reason"], "手动关闭")
            lines.append("关闭原因：" + reason)
        if not a["active"]:
            if a["mode"] == "off" and not readonly:
                lines.append("账号定时已关闭，重登不会自动开启。")
            lines.append(f"恢复授权：/社签 重登 A{a['num']}")
        elif not a["sync"] or not roles:
            lines.append(f"重新查询角色：/社签 刷新 A{a['num']}")
        elif not readonly:
            if not chosen:
                if a["mode"] == "off":
                    lines.append("请先选角，再手动开启定时。")
                elif a["off_reason"] == "已移除全部角色":
                    lines.append("已移除全部角色，重新选角后沿用原定时设置。")
                lines.append(f"查看角色：/社签 角色 A{a['num']}")
            if a["mode"] == "off":
                lines.append(f"使用默认时间开启：/社签 自动 A{a['num']} 开")
            elif not valid_time(clock) or a["mode"] not in ("custom", "follow"):
                if not custom:
                    lines.append("请管理员检查默认时间，或选角后指定个人时间。")
                lines.append(f"自定义示例：/社签 自动 A{a['num']} 开 09:30")
        if not readonly and not self.settings.master:
            lines.append(
                "总开关关闭期间不执行定时。"
                if not a["active"] or not chosen or not a["sync"]
                else "仍可手动签到。"
                if state == "已暂停 · 总开关关闭"
                else "总开关关闭期间仍可手动签到。"
            )
        return timed("\n".join(lines))

    def preview(self, owner):
        accounts = self.accounts(owner)
        fingerprint = (
            self.settings,
            tuple(
                (a["id"], a["version"], a["generation"], a["plan"]) for a in accounts
            ),
        )
        changes = []
        lines = [
            "⏰ 批量开启 · 仅本人账号",
            *self.settings.schedule_summary(),
            "只修改带箭头的账号：当前 → 确认后。",
            "确认将开启这些账号，替换自定义时间，保留选角。",
        ]
        enabled = 0
        for a in accounts:
            name = heading(a)
            old, before = self.effective(a)
            if not self.eligible(a):
                if PROVIDERS[a["channel"]].readonly:
                    reason = "社区只读"
                elif not a["active"]:
                    reason = "需重登"
                elif not a["sync"]:
                    reason = "角色未同步"
                else:
                    reason = "未选择角色"
                lines.append(f"{name}：{reason}，跳过")
                continue
            if a["mode"] == "follow":
                lines.append(f"{name}：已使用默认时间，跳过")
                continue
            new, after = self.effective(a, "follow")
            enabled += int(bool(new and not old))
            changes.append(a["id"])
            if a["mode"] == "custom" and not old and valid_time(a["custom_hm"]):
                before += f" · 自定义 {a['custom_hm']}"
            if not new:
                after = "使用默认时间，" + after
            lines.append(f"{name}：{before} → {after}")
        lines.append(
            f"将修改 {len(changes)} 个账号，其中 {enabled} 个将新增有效计划。不会立即签到。"
            if changes
            else "没有需要修改的账号，未做更改。"
        )
        if changes and not self.settings.master:
            lines.append(
                "当前总开关关闭。确认后只保存账号设置；总开关恢复时，符合条件的账号将按届时的默认设置执行。"
            )
        if changes and not self.settings.clock:
            lines.append("默认时间无效，确认后原自定义计划也将暂停。")
        return fingerprint, changes, "\n".join(lines)

    def restore_defaults(self, owner, origin, expected):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current, ids, _ = self.preview(owner)
            if current != expected or self.closed:
                raise Notice("设置或账号已变化，操作取消。请重新预览。")
            for aid in ids:
                self.set_mode(aid, "follow", origin)
        status = ""
        if not self.settings.master:
            status = "总开关关闭，定时仍暂停。\n"
        elif not self.settings.clock:
            status = "默认时间无效，定时仍暂停。\n"
        return f"已保存 {len(ids)} 个账号的默认时间计划，未触发签到。\n{status}查看计划：/社签 自动"

    def due(self, at, *, enqueue=False):
        ts = int(at.timestamp())
        runs = []
        with self.db:
            rows = list(
                self.db.execute(
                    "SELECT * FROM accounts WHERE active AND due>0 AND due<=? ORDER BY due,id",
                    (ts,),
                )
            )
            for a in rows:
                new_time = int(next_time(a["hm"], at).timestamp())
                updated = self.db.execute(
                    "UPDATE accounts SET due=? WHERE id=? AND due=? AND plan=?",
                    (new_time, a["id"], a["due"], a["plan"]),
                )
                if updated.rowcount and ts - a["due"] < 60:
                    runs.append(a)
                    if enqueue:
                        members = {
                            str(r["id"]): r["epoch"]
                            for r in self.roles(a["id"], True)
                            if r["chosen_at"] < a["due"]
                        }
                        self.db.execute(
                            "INSERT OR REPLACE INTO scheduled VALUES(?,?,?,?,?)",
                            (
                                a["id"],
                                a["due"],
                                a["plan"],
                                a["generation"],
                                json.dumps(members),
                            ),
                        )
            self.db.execute(
                "DELETE FROM ledger WHERE day<? AND role IS NULL OR day<?",
                (
                    at.date().isoformat(),
                    (at.date() - timedelta(days=self.settings.days - 1)).isoformat(),
                ),
            )
        return runs

    def describe(self, a):
        roles = self.roles(a["id"])
        return "\n".join(
            [
                heading(a),
                f"已选角色：{sum(r['chosen'] for r in roles)}/{len(roles)}",
                self.schedule(a),
            ]
        )

    def overview(self, owner, *, plans=False):
        accounts = self.accounts(owner)
        if not accounts:
            return "暂无账号，发送 /社签 绑定 米游社 开始。"
        parts = ["⏰ 自动签到计划" if plans else "📋 我的账号"]
        for a in accounts:
            parts.append(
                heading(a) + "\n" + self.schedule(a, plan=True)
                if plans
                else self.describe(a)
            )
        return timed("\n\n".join(parts))

    def role_view(self, a, *, message=""):
        aid = a["id"]
        rows = self.roles(aid)
        count = sum(r["chosen"] for r in rows)
        readonly = PROVIDERS[a["channel"]].readonly
        lines = ["🎮 " + heading(a) + (" · 只读" if readonly else "")]
        if message:
            lines.append(message)
        lines.extend([f"已选角色：{count}/{len(rows)}", ""])
        lines.extend(
            f"{'☑' if r['chosen'] else '□'} R{r['num']} {r['label']}" for r in rows
        )
        if not message:
            lines.append(
                "角色同步：" + (short_date(a["sync"]) if a["sync"] else "尚未同步")
            )
        if not a["active"]:
            lines.append(
                f"授权已暂停，显示上次同步结果。请重登：/社签 重登 A{a['num']}"
            )
        elif not rows or not a["sync"]:
            lines.append(f"暂无可用角色，请刷新：/社签 刷新 A{a['num']}")
        elif not readonly and not count:
            clock = a["custom_hm"] if a["mode"] == "custom" else self.settings.clock
            if a["mode"] == "off":
                lines.append(f"选角后仍关闭，开启定时：/社签 自动 A{a['num']} 开")
            elif not self.settings.master or not valid_time(clock):
                reason = "总开关关闭" if not self.settings.master else "时间无效"
                lines.append(f"{reason}，选角后暂不执行定时。")
            else:
                when = "重新选角" if a["off_reason"] == "已移除全部角色" else "首次选角"
                lines.append(f"{when}后每天 {clock} 自动签到，从下个计划时间开始。")
            if a["mode"] != "off":
                lines.append(f"仅手动签到，选角前先发：/社签 自动 A{a['num']} 关")
            example = " ".join(f"R{r['num']}" for r in rows[:2])
            lines.append(f"选角示例：/社签 选择 A{a['num']} {example}")
        elif not readonly:
            lines.append(f"查看计划：/社签 自动 A{a['num']}")
            if a["mode"] != "off":
                lines.append(f"关闭定时：/社签 自动 A{a['num']} 关")
            else:
                lines.append(f"开启定时：/社签 自动 A{a['num']} 开")
        return timed("\n".join(lines))

    def select(self, a, op, values):
        if PROVIDERS[a["channel"]].readonly:
            raise Notice("该社区仅支持查看角色，暂不支持签到。")
        if op != "移除" and (not a["active"] or not a["sync"]):
            raise Notice("请先重登或刷新角色。")
        rows = self.roles(a["id"])
        before = {r["id"] for r in rows if r["chosen"]}
        requested = {r["id"] for r in self.targets(a, values)}
        after = {
            "选择": requested,
            "添加": before | requested,
            "移除": before - requested,
        }[op]
        with self.db:
            chosen_at = int(now().timestamp())
            for rid in before ^ after:
                self.db.execute("UPDATE roles SET epoch=epoch+1 WHERE id=?", (rid,))
                if rid in after:
                    self.db.execute(
                        "INSERT INTO choices(role, chosen_at) VALUES(?,?)",
                        (rid, chosen_at),
                    )
                else:
                    self.db.execute("DELETE FROM choices WHERE role=?", (rid,))
            self.db.execute(
                "UPDATE accounts SET version=version+1 WHERE id=?", (a["id"],)
            )

            if bool(before) != bool(after):
                # Empty choices stop execution, not the account preference.
                # Invalidate the old plan even when the master is paused.
                self.db.execute(
                    "UPDATE accounts SET off_reason=? WHERE id=? AND mode!='off'",
                    ("" if after else "已移除全部角色", a["id"]),
                )
                self.replan(a["id"], force=True)
        a = self.account(a["owner"], a["id"])

        def fmt(values):
            return " ".join(f"R{r['num']}" for r in rows if r["id"] in values) or "无"

        lines = [
            heading(a),
            "名单已保存，未触发签到。"
            if before != after
            else "名单未变化，未触发签到。",
            f"现名单：{fmt(after)}",
        ]
        for row in rows:
            rid = row["id"]
            if (rid in before) != (rid in after):
                change = "新增" if rid in after else "移除"
                lines.append(f"{change}：R{row['num']} {row['label']}")
        if before - after:
            lines.append("已发出的请求无法撤回。")
        lines.append(f"已选角色：{len(after)}/{len(rows)}")
        lines.append(self.schedule(a))
        if not after and before:
            lines.append(
                "已移除全部角色，重新选角后"
                + ("仍需手动开启。" if a["mode"] == "off" else "沿用原定时设置。")
            )
        if not a["active"]:
            lines.append(f"恢复授权：/社签 重登 A{a['num']}")
        elif after:
            lines.append(f"手动签到：/社签 签到 A{a['num']}")
            if a["mode"] == "off":
                lines.append(f"开启定时：/社签 自动 A{a['num']} 开")
            else:
                lines.append(f"关闭定时：/社签 自动 A{a['num']} 关")
        return timed("\n".join(lines))

    def destructive(self, a, op):
        current = self.account(a["owner"], a["id"])
        if not self.matches(a):
            raise Notice("状态已变化，操作取消。")
        with self.db:
            if current["mode"] != "off":
                self.disable(a["id"], reason="已清空名单")
            else:
                self.replan(a["id"], force=True)
            self.db.execute(
                "DELETE FROM choices WHERE role IN (SELECT id FROM roles WHERE account=?)",
                (a["id"],),
            )
            self.db.execute(
                "UPDATE roles SET epoch=epoch+1 WHERE account=?", (a["id"],)
            )
            if op == "解绑":
                self.db.execute(
                    "UPDATE ledger SET detail='' WHERE role IN (SELECT id FROM roles WHERE account=?)",
                    (a["id"],),
                )
                self.db.execute("DELETE FROM accounts WHERE id=?", (a["id"],))
                self.db.execute(
                    "UPDATE accounts SET version=version+1 WHERE owner=? AND id>?",
                    (a["owner"], a["id"]),
                )
                current_list = self.accounts(a["owner"])
                moves = [
                    f"A{x['num'] + 1} → {heading(x)}"
                    for x in current_list
                    if x["id"] > a["id"]
                ]
                lines = [
                    f"已解绑：原 {heading(a)}",
                    "已停止该账号的自动签到。已发出的请求无法撤回。",
                ]
                if moves:
                    lines.extend(["", "账号编号已更新：", *moves])
                lines.extend(["", "当前账号：", *[heading(x) for x in current_list]])
                lines.append("请使用最新编号操作。" if current_list else "暂无账号。")
                return "\n".join(lines)
            elif op != "清空":
                raise Notice("无效操作")
        note = "重新选角后仍需手动开启。" if op == "清空" else ""
        return f"{heading(a)}\n已{op}，自动签到已关闭。{note}已发出的请求无法撤回。"

    def history(self, owner, params):
        if params and params[0].upper().startswith("A"):
            accounts = [self.resolve(owner, params[0])]
            params = params[1:]
        else:
            accounts = self.accounts(owner)
        if not accounts:
            raise Notice("暂无账号，发送 /社签 绑定 米游社 开始。")
        if len(params) > 1:
            raise Notice("用法：/社签 记录 [A1] [昨天、7天或 YYYY-MM-DD]")
        today = now().date()
        value = params[0] if params else "今天"
        if value in ("昨天", "今天"):
            day = today - timedelta(days=int(value == "昨天"))
        elif re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            try:
                day = datetime.strptime(value, "%Y-%m-%d").date()
            except ValueError:
                raise Notice("日期无效，请使用 YYYY-MM-DD。") from None
        elif re.fullmatch("[1-9][0-9]?天", value):
            length = int(value[:-1])
            if length > self.settings.days:
                raise Notice(f"只保留最近 {self.settings.days} 天记录，含今天。")
            since = today - timedelta(days=length - 1)
            title = f"📅 本地记录 · {short_date(since.isoformat())} 至 {short_date(today.isoformat())}"
            return timed(
                "\n\n".join(
                    [
                        title,
                        *(
                            self.daily_counts(a, since.isoformat(), today.isoformat())
                            for a in accounts
                        ),
                    ]
                ),
                dates=True,
            )
        else:
            raise Notice("用法：/社签 记录 [A1] [昨天、7天或 YYYY-MM-DD]")
        if not 0 <= (today - day).days < self.settings.days:
            raise Notice(
                f"只可查询最近 {self.settings.days} 天，含今天，不能查询未来。"
            )
        title = "📅 本地记录 · " + short_date(day.isoformat())
        return timed(
            "\n\n".join([title, *(self.records(a, day.isoformat()) for a in accounts)]),
            dates=True,
        )

    def daily_counts(self, a, since, until):
        rows = self.db.execute(
            """SELECT day,state,count(*) AS n FROM ledger JOIN roles ON roles.id=ledger.role
            WHERE roles.account=? AND day BETWEEN ? AND ? GROUP BY day,state ORDER BY day DESC,state""",
            (a["id"], since, until),
        )
        groups = {}
        for r in rows:
            groups.setdefault(r["day"], []).append(f"{r['state']} {r['n']}")
        body = (
            "\n".join(
                short_date(day) + " · " + "｜".join(items)
                for day, items in groups.items()
            )
            or "暂无签到记录。"
        )
        return heading(a) + "\n" + body

    def records(self, a, day=None):
        today = now().date().isoformat()
        day = day or today
        rows = self.db.execute(
            """SELECT r.id,r.label,r.valid,l.state,l.detail FROM roles r LEFT JOIN ledger l ON r.id=l.role AND l.day=?
           WHERE r.account=? AND (l.role IS NOT NULL OR (?=1 AND r.id IN (SELECT role FROM choices))) ORDER BY r.valid DESC,r.position,r.id""",
            (day, a["id"], int(day == today)),
        )
        names = {r["id"]: f"R{r['num']}" for r in self.roles(a["id"])}
        lines = [
            f"{names.get(r['id'], '已失效 ·')} {r['label']}\n"
            + outcome_text(r["state"] or "暂无本地记录", r["detail"] or "")
            for r in rows
        ]
        return heading(a) + "\n" + ("\n".join(lines) or "暂无签到记录。")
