import sys
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType

import httpx
import pytest

# Test this checkout even when the directory has a different local name.
_name = "astrbot_plugin_role_sign"
_package = ModuleType(_name)
_package.__path__ = [str(Path(__file__).resolve().parents[1])]
_package.__package__ = _name
_package.__spec__ = ModuleSpec(_name, loader=None, is_package=True)
_package.__spec__.submodule_search_locations = _package.__path__
sys.modules[_name] = _package

from astrbot_plugin_role_sign.engine import Engine
from astrbot_plugin_role_sign.providers import PROVIDERS, Role, Session


@pytest.fixture(autouse=True)
def blocked(monkeypatch):
    async def block(*args, **kwargs):
        pytest.fail("network blocked")

    monkeypatch.setattr(httpx.AsyncClient, "send", block)


class Dummy(Session):
    interval = 0

    async def login(self):
        self.uid = self.raw.split(":")[0]

    async def roles(self):
        if self.failure:
            raise self.failure
        return self.items.copy()

    async def submit(self, role):
        self.calls.append((self.uid, role.key))
        if self.submit_error:
            raise self.submit_error
        return "成功", "苹果×1"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv("ROLE_SIGN_KEY", raising=False)
    monkeypatch.setitem(PROVIDERS, "测试", Dummy)
    Dummy.calls = []
    Dummy.failure = None
    Dummy.submit_error = None
    Dummy.items = [
        Role("g", "s1", "123", "同名"),
        Role("g", "s2", "123", "同名"),
        Role("h", "s1", "222", "其他"),
    ]
    e = Engine(tmp_path)
    yield e
    e.db.close()
