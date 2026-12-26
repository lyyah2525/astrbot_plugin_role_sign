"""Load either the current checkout or an installer copy in a disposable AstrBot root."""

import asyncio
import importlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import yaml
from PIL import Image


def main():
    if not __debug__:
        raise SystemExit("Do not disable validation assertions")
    folder = Path(__file__).resolve().parents[1]
    name = "astrbot_plugin_role_sign"
    info = yaml.safe_load((folder / "metadata.yaml").read_text())
    plugin_version, author = info["version"], info["author"]
    with tempfile.TemporaryDirectory() as temp:
        tmp = Path(temp).resolve()
        os.environ["ASTRBOT_ROOT"] = str(tmp / "sandbox")
        os.environ.pop("ROLE_SIGN_KEY", None)
        os.environ["ASTRBOT_RELOAD"] = "0"
        from astrbot.core.star.star_manager import PluginManager as M
        from astrbot.core.star.updater import _PluginUpdater as U

        dest = tmp / "sandbox" / "data" / "plugins" / name
        assert U.inspect_plugin_directory(folder)["metadata"]["name"] == name
        if len(sys.argv) == 2:
            check_copy = tmp / "verify.zip"
            check_copy.write_bytes(Path(sys.argv[1]).read_bytes())
            assert U.validate_plugin_archive(str(check_copy)) == name + "/metadata.yaml"
            assert (
                U.inspect_plugin_archive(str(check_copy))["metadata"]
                == U.inspect_plugin_directory(folder)["metadata"]
            )
            U()._extract_plugin_archive(str(check_copy), str(dest))
        else:
            shutil.copytree(
                folder,
                dest,
                ignore=shutil.ignore_patterns(
                    ".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache"
                ),
                symlinks=True,
            )
        assert (dest / "main.py").read_bytes() == (folder / "main.py").read_bytes()
        logo = dest / "logo.png"
        assert logo.read_bytes() == (folder / "logo.png").read_bytes()
        with Image.open(logo) as image:
            assert image.format == "PNG" and image.size == (256, 256)
            image.load()
            assert not image.info and image.n_frames == 1
        loaded = M._load_plugin_metadata(str(dest))
        assert (
            loaded.name == name
            and loaded.version == plugin_version
            and loaded.author == author
            and loaded.repo == info["repo"]
        )
        print("Extracted metadata:", loaded.author, loaded.version)
        assert M._validate_astrbot_version_specifier(loaded.astrbot_version)[0]
        from astrbot.core.config.astrbot_config import AstrBotConfig

        schema = M._load_plugin_config_schema(str(dest / "_conf_schema.json"))
        assert (
            schema["notifications"]["invisible"]
            and schema["notifications"]["default"] == ""
        )
        visible = {
            k: [key for key, item in v["items"].items() if not item.get("invisible")]
            for k, v in schema.items()
            if not v.get("invisible")
        }
        assert {k: len(v) for k, v in visible.items()} == {
            "schedule": 2,
            "messages": 4,
            "execution": 3,
            "history": 1,
            "lan": 2,
        }
        assert schema["lan"]["items"]["lan_port"]["default"] == 6199
        assert visible["schedule"] == ["master", "clock"]
        schedule = schema["schedule"]["items"]
        assert all(schedule[k]["invisible"] for k in ["hour", "minute"])
        assert schedule["clock"]["options"] == [
            f"{h:02}:{m:02}" for h in range(24) for m in range(0, 60, 5)
        ]
        from astrbot.core.star import star_manager as sm
        from astrbot.core.star.context import Context
        from astrbot.dashboard.services.config_service import (
            ConfigDisplayService,
            ConfigFileService,
        )

        root = tmp / "sandbox"
        sys.path.insert(0, str(root))

        async def check():
            config = AstrBotConfig(str(tmp / "isolated.json"), schema={})
            ctx = Context(asyncio.Queue(), config, *([None] * 9))
            pm = M(ctx, config)
            pm.reserved_plugin_path = str(tmp / "no-builtin")

            def prepare_config():
                assert Path(
                    pm.plugin_store_path
                ).resolve() == dest.parent.resolve() and dest.resolve().is_relative_to(
                    tmp
                )
                cfgdir = Path(pm.plugin_config_path)
                assert cfgdir.resolve().is_relative_to(tmp)
                cfgdir.mkdir(parents=True, exist_ok=True)
                config_path = cfgdir / (name + "_config.json")
                config_path.write_text(
                    json.dumps(
                        {
                            "schedule": {
                                "clock": "split",
                                "hour": "08",
                                "minute": "31",
                                "master": False,
                            }
                        }
                    )
                )
                return config_path

            config_path = await asyncio.to_thread(prepare_config)
            lifecycle = SimpleNamespace(plugin_manager=pm, astrbot_config=config)
            display = ConfigDisplayService(lifecycle)
            editor = ConfigFileService(lifecycle)
            # Use real plugin lifecycle and dashboard services with isolated host preferences.
            prefs = SimpleNamespace(
                global_get=AsyncMock(
                    side_effect=lambda key, default: (
                        [] if key == "inactivated_plugins" else default
                    )
                )
            )
            with (
                patch.object(sm, "sp", prefs),
                patch.object(sm, "legacy_setting", AsyncMock(return_value=[])),
                patch.object(sm, "global_settings", AsyncMock(return_value={})),
            ):
                ok, err = await pm.load(specified_dir_name=name)
                assert ok, err
                loaded = ctx.get_registered_star(name)
                assert (
                    loaded.initialized
                    and loaded.activated
                    and await asyncio.to_thread(Path(loaded.module.__file__).resolve)
                    == (dest / "main.py").resolve()
                )
                assert loaded.logo_path and Path(loaded.logo_path) == logo
                plugin = loaded.star_cls
                assert info["repo"] in importlib.import_module(loaded.module_path).HELP
                assert plugin.settings.clock == "08:31" and not plugin.settings.master
                assert plugin.settings.lan_port == 6199 and plugin.portal.runner is None
                fingerprint = None
                data_dir = plugin.engine.folder.resolve()
                assert data_dir.is_relative_to(tmp) and not plugin.engine.accounts(
                    "test"
                )
                assert not plugin.engine.due(
                    importlib.import_module(loaded.module_path).now()
                )
                for clock, expected in [("08:31", 289), ("00:05", 288)]:
                    payload = display.get_plugin_config(name)
                    options = payload["metadata"][name]["items"]["schedule"]["items"][
                        "clock"
                    ]["options"]
                    assert (
                        payload["config"]["schedule"]["clock"] == "08:31"
                        and "08:31" in options
                        and len(options) == 289
                    )
                    config_data = json.loads(json.dumps(payload["config"]))
                    if fingerprint is None:
                        config_data["lan"] = {
                            "lan_ip": "192.168.1.20",
                            "lan_port": 6537,
                        }
                    else:
                        assert config_data["lan"]["lan_port"] == 6537
                    config_data["schedule"]["clock"] = clock
                    config_data["messages"]["policy"] = "异常"
                    await editor.save_plugin_configs(config_data, name)
                    assert not plugin.jobs and plugin.engine is None
                    reloaded = ctx.get_registered_star(name)
                    assert reloaded.logo_path and Path(reloaded.logo_path) == logo
                    plugin = reloaded.star_cls
                    assert (
                        plugin.settings.lan_port == 6537
                        and plugin.portal.runner is None
                    )
                    assert plugin.portal.fingerprint and (
                        not fingerprint or fingerprint == plugin.portal.fingerprint
                    )
                    fingerprint = plugin.portal.fingerprint
                    assert (
                        plugin.settings.clock == clock
                        and plugin.settings.policy == "异常"
                        and not plugin.settings.master
                    )
                    assert (
                        len(
                            display.get_plugin_config(name)["metadata"][name]["items"][
                                "schedule"
                            ]["items"]["clock"]["options"]
                        )
                        == expected
                    )
                print(
                    "Default 6199, custom 6537, TLS certificate reuse and no listener at reload OK"
                )
                print(
                    "Dashboard load, legacy 08:31, resave, reload and 00:05 switch OK"
                )
                assert (
                    dest.is_dir()
                    and not dest.is_symlink()
                    and dest.parent == root / "data" / "plugins"
                )
                print("AstrBot recognized the 256x256 plugin logo on load and reload")
                await pm.uninstall_plugin(name, delete_config=False, delete_data=False)
                assert ctx.get_registered_star(name) is None and not dest.exists()
                assert (
                    not plugin.jobs
                    and plugin.engine is None
                    and (data_dir / "roles.db").exists()
                    and config_path.exists()
                )

        asyncio.run(check())
        print(
            "archive inspect, extract, metadata, initialization, shutdown and uninstall OK"
        )


if __name__ == "__main__":
    main()
