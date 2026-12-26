"""Trusted host terminal only. No tokens in argv, logs or AstrBot messages."""

import argparse
import getpass
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


def owner_key(platform, sender):
    if not platform or not sender:
        raise ValueError("unknown user")
    return json.dumps([str(platform), str(sender)], ensure_ascii=False)


def pickup(folder, box, owner, channel):
    inbox = folder / "inbox"
    if not inbox.is_dir():
        return None
    for p in sorted(inbox.glob("*.pending")):
        try:
            raw = p.read_bytes()
            data = json.loads(box.decrypt(raw, ttl=300))
        except (InvalidToken, ValueError, FileNotFoundError):
            if p.exists() and time.time() - p.stat().st_mtime > 300:
                p.unlink(missing_ok=True)
            continue
        if data["owner"] == owner and data["channel"] == channel:
            p.unlink()
            return data["credential"]
    return None


def main():
    parser = argparse.ArgumentParser(
        description="仅在本人可信的 AstrBot 主机终端使用。确认用户身份后再导入。"
    )
    parser.add_argument(
        "data_dir", type=Path, help="包含 roles.db 的插件数据目录，不是代码目录"
    )
    parser.add_argument("platform", help="AstrBot 平台实例 ID")
    parser.add_argument("sender", help="本人在该平台的发送者 ID")
    parser.add_argument("channel", choices=["库街区", "塔吉多"])
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("需要交互式终端，不支持管道或聊天输入。")
    folder = args.data_dir.resolve(strict=True)
    if not (folder / "roles.db").is_file():
        parser.error("请先加载插件，并指定其数据目录。")
    box = Fernet(
        os.environ.get("ROLE_SIGN_KEY") or (folder / "secret.key").read_bytes().strip()
    )
    owner = owner_key(args.platform, args.sender)
    print(
        f"导入 {args.channel} → 平台 {args.platform}，用户 {args.sender}。请核对接收人。"
    )
    prompt = (
        "Token 或凭据 JSON" if args.channel == "库街区" else "refreshToken 或凭据 JSON"
    )
    raw = getpass.getpass(prompt + "（不回显）：").strip()
    if not raw or len(raw) > 16384:
        parser.error("凭据长度无效。")
    inbox = folder / "inbox"
    inbox.mkdir(mode=0o700, exist_ok=True)
    if inbox.is_symlink():
        parser.error("目录无效")
    payload = json.dumps(
        {"owner": owner, "channel": args.channel, "credential": raw}
    ).encode()
    with tempfile.NamedTemporaryFile(dir=inbox, delete=False) as f:
        f.write(box.encrypt(payload))
    os.replace(f.name, Path(f.name + ".pending"))
    print(
        "已写入一次性加密导入项，尚未绑定。请在 5 分钟内用上述用户身份私聊机器人，发送对应社区的绑定命令或原账号的重登命令。领取后若授权失败，请重新导入。"
    )


if __name__ == "__main__":
    main()
