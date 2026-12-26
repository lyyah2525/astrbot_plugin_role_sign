# 离线测试

使用隔离的 Python 3.12 环境，在仓库根目录执行：

```sh
python -m pip install -r requirements.txt astrbot==4.30.5 pytest==9.2.0 pytest-asyncio==1.5.0
ASTRBOT_ROOT="$(mktemp -d)" python -I -B -m pytest tests -q -p no:cacheprovider
python -I -B tests/check_astrbot.py
```

所有身份、角色、昵称和凭据都是合成样例。HTTPX 请求由测试拦截，HTTPS 测试使用本机回环连接。不要使用真实社区账号、生产配置或生产数据。最后一条命令仅在临时目录中加载、重载和卸载插件。安装依赖需要网络。

在 Git 工作区可另行安装 `detect-secrets==1.5.0` 与 `ruff==0.17.8`，运行 `python -I -B .github/check_public.py`、`ruff check . .github/check_public.py` 和 `ruff format --check . .github/check_public.py`。扫描不在线验证任何令牌。
