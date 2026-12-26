"""Build the installable ZIP from tracked blobs, never from test output."""

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import yaml

ROOT = Path(__file__).resolve().parents[1]
NAME = "astrbot_plugin_role_sign"


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def validate_tag(tag, metadata):
    if not re.fullmatch(
        r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", tag
    ):
        raise ValueError("Expected a stable vMAJOR.MINOR.PATCH tag")
    if metadata["name"] != NAME or tag != "v" + metadata["version"]:
        raise ValueError("Tag must match metadata.yaml")


def build(tag, output):
    validate_tag(tag, yaml.safe_load(git("show", "HEAD:metadata.yaml")))
    paths = (ROOT / ".github/installer.txt").read_text().splitlines()
    if not {
        "main.py",
        "metadata.yaml",
        "logo.png",
        "LICENSE",
        "NOTICE.md",
        "requirements.txt",
    } <= set(paths) or len(paths) != len(set(paths)):
        raise ValueError("Invalid installer manifest")
    blobs = {}
    for path in paths:
        if path != "logo.png" and not re.fullmatch(
            r"(?:(?:providers|licenses|docs)/)?[\w-]+(?:\.[0-9]+)*\.(?:py|txt|html|md|yaml|json)|LICENSE",
            path,
        ):
            raise ValueError(f"Unexpected installer path: {path!r}")
        if not git("ls-tree", "HEAD", "--", path).startswith(
            (b"100644 blob ", b"100755 blob ")
        ):
            raise ValueError(f"Expected regular tracked file: {path!r}")
        data = git("show", f"HEAD:{path}")
        if (ROOT / path).read_bytes() != data:
            raise ValueError(f"File changed during tests: {path!r}")
        blobs[str(PurePosixPath(NAME, path))] = data
    # Preserve ZIP timestamps from the previously verified local v1.5.3 build.
    stamp = (2026, 12, 26, 17, 5, 36) if tag == "v1.5.3" else (1980, 1, 1, 0, 0, 0)
    output.mkdir(parents=True, exist_ok=True)
    dest = output / f"{NAME}-{tag}.zip"
    with ZipFile(dest, "x") as z:
        for name, data in blobs.items():
            z.writestr(
                ZipInfo(name, stamp), data, compress_type=ZIP_DEFLATED, compresslevel=9
            )
    with ZipFile(dest) as z:
        if (
            z.testzip()
            or z.namelist() != list(blobs)
            or any(z.read(n) != data for n, data in blobs.items())
        ):
            raise ValueError("Installer verification failed")
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    print(dest.name, len(blobs), "files, SHA-256:", digest)
    changelog = blobs[f"{NAME}/CHANGELOG.md"].decode()
    notes = changelog.split(f"## {tag}\n", 1)[1].split("\n## ", 1)[0].strip()
    if not notes:
        raise ValueError("Missing release notes")
    (output / "notes.md").write_text(
        f"""多社区角色签到 · AstrBot 插件 {tag}

米游社、森空岛、库街区支持按已选角色手动或定时签到。塔吉多仅支持角色查询。新角色不会自动加入签到名单。

### 本版更新

{notes}

### 安装与更新

1. 使用 AstrBot 4.30.x 或更新的 4.x 版本。更新前先备份插件数据、配置和对应密钥。
2. 在下方 **Assets** 下载 **`{dest.name}`**，在插件管理中从文件安装，无需解压。不要选择 GitHub 自动生成的 Source code 压缩包。
3. 私聊机器人发送 `/社签`。只想手动签到时，请在首次选角前关闭该账号的自动签到。

[使用说明](https://github.com/{os.environ["GITHUB_REPOSITORY"]}/tree/{tag}#readme) · 非官方插件，请遵守各社区规则。不要在聊天或 Issue 中发送凭据。

SHA-256：`{digest}`
""",
        encoding="utf-8",
    )


if __name__ == "__main__":
    build(sys.argv[1], Path(sys.argv[2]))
