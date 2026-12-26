"""Offline checks shared by the local release gate and GitHub Actions."""

import hashlib
import os
import re
import subprocess
from pathlib import Path

import yaml
from detect_secrets.core.scan import scan_file
from detect_secrets.settings import default_settings

ROOT = Path(__file__).resolve().parents[1]
NAME = "astrbot_plugin_role_sign"
# Exact lines verified against the pinned AUTO-MAS sources, not personal credentials.
KNOWN = {
    "providers/skland.py": "2231f5bdf08865fe60ba77388c5112a9ef546f36ea2d2b1129abf2d72605afb2",
    "providers/miyoushe_qr.py": "8825290aef12611b95e482a5d7c0dea5b74eb0c80ee8fdf8c0ae9f63274de29c",
    "providers/constants.py": "a05a43ca00e8288cb843edb3d9467bfa4af3f7f351152df0ae4443804e962586",
    "providers/miyoushe.py": "c0d14d1cf1e7b684ab1dc77def77e89d3775caafac6941dedc57b6568e1b6ffb",
    "providers/taygedo.py": "936e121f0f5a84459c6e4d2b0f5abdbe94890d15fbaf6e04645c0adca275376d",
}


def check():
    os.chdir(ROOT)
    paths = set(
        subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"]
        )
        .decode()
        .split("\0")
    ) - {""}
    bad = []
    with default_settings() as settings:
        settings.disable_filters(
            "detect_secrets.filters.common.is_ignored_due_to_verification_policies"
        )
        for name in sorted(paths):
            p = Path(name)
            if (
                p.is_symlink()
                or not p.is_file()
                or not p.resolve().is_relative_to(ROOT)
                or (
                    p.suffix
                    not in {
                        ".py",
                        ".md",
                        ".yml",
                        ".yaml",
                        ".txt",
                        ".html",
                        ".json",
                        ".ini",
                        ".toml",
                    }
                    and name not in {"LICENSE", ".gitignore"}
                )
                or p.stat().st_size > 1000000
                or any(
                    part
                    in {"archive", "releases", "data", "plugin_data", "inbox", ".env"}
                    for part in p.parts
                )
            ):
                bad.append(f"Unexpected file: {name!r}")
                continue
            text = p.read_text(encoding="utf-8")
            if "\0" in text or re.search(
                r"[/]Users/[^/\s]+/|[/]home/[^/\s]+/|[A-Za-z]:\\Users\\|/bind#[\w-]{24,}|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----",
                text,
            ):
                bad.append(f"Private data pattern: {name!r}")
            for hit in scan_file(name):
                line = text.splitlines()[hit.line_number - 1]
                # The scanner flags its own SHA-256 manifest.
                if name == ".github/check_public.py" and line.strip() in {
                    f'"{k}": "{v}",' for k, v in KNOWN.items()
                }:
                    continue
                if hashlib.sha256(line.encode()).hexdigest() != KNOWN.get(name):
                    bad.append(f"{name!r}:{hit.line_number} {hit.type}")
            if p.suffix == ".md":
                for link in re.findall(r"\]\(([^)\s]+)\)", text):
                    if link.startswith(("https://", "#")):
                        continue
                    target = (p.parent / link.split("#")[0]).resolve()
                    if (
                        not target.is_relative_to(ROOT)
                        or target.relative_to(ROOT).as_posix() not in paths
                    ):
                        bad.append(f"Invalid documentation link: {name!r}")
    if bad:
        raise SystemExit("\n".join(bad))
    info = yaml.safe_load(Path("metadata.yaml").read_text())
    v = info["version"]
    a = info["author"]
    if info["name"] != NAME or not re.fullmatch(r"\d+\.\d+\.\d+(?:rc\d+)?", v):
        raise SystemExit("Invalid name/version")
    repo = info.get("repo", "")
    if not re.fullmatch(r"https://github\.com/[A-Za-z0-9-]+/" + NAME, repo):
        raise SystemExit("Invalid GitHub repository URL")
    for path, markers in {
        "main.py": [repo],
        "README.md": [f"插件 v{v}", f"插件作者：{a}", f"{NAME}-v{v}.zip", repo],
        "NOTICE.md": [f"多社区角色签到 {v} · 插件作者：{a}"],
        "CHANGELOG.md": [f"## v{v}\n"],
    }.items():
        if not all(s in Path(path).read_text() for s in markers):
            raise SystemExit(f"Version or author mismatch: {path}")
    ref = os.environ.get("GITHUB_REF", "")
    if ref.startswith("refs/tags/") and ref != "refs/tags/v" + v:
        raise SystemExit("Release tag mismatch")
    print(f"Public checks: {len(paths)} files, v{v}, links and offline secret scan OK")


if __name__ == "__main__":
    check()
