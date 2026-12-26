# 来源与许可

多社区角色签到 1.5.4 · 插件作者：Lyyah · 2026-12-26 · GNU AGPL-3.0-or-later，许可全文见 `LICENSE`。本插件是独立改编版本，不代表 AUTO-MAS、AstrBot 或相关游戏和社区的官方立场，不提供任何担保。

基于 [AUTO-MAS 固定版本 b3b79d9382e91732f7c596815c23979299aa9de0](https://github.com/AUTO-MAS-Project/AUTO-MAS/tree/b3b79d9382e91732f7c596815c23979299aa9de0)。`providers/` 内的 `miyoushe.py`、`miyoushe_qr.py`、`skland.py`、`kuro.py`、`taygedo.py` 选取自上游 `app/tools/` 同名文件，`constants.py` 选取自 `app/utils/constants.py`。原作者与第三方项目的具体声明、署名及链接保留于各文件头部。

米游社 Passport 扫码和会话换取的协议字段参考了 [MiyoQian](https://github.com/Marchen-orz/MiyoQian/tree/c769849accebafd53dc771b79895cdf6752e0667) 与 [MihoyoBBSTools](https://github.com/Womsxd/MihoyoBBSTools/tree/33a012d8f654b6392d55450d274fff44a0e4b4ee) 的公开实现。

本插件从桌面程序中提取社区相关协议，改为异步、按用户隔离的 AstrBot 插件。移除桌面自动化、账号级任务和上游登录界面；增加角色选择、定时、记录、凭据加密及本地导入。塔吉多仅支持角色查询。v1.5.2 调整公开目录、说明、测试与发布校验。v1.5.3 补充[源码仓库](https://github.com/lyyah2525/astrbot_plugin_role_sign)和安装入口。v1.5.4 新增插件图标，更新项目首页、库街区绑定说明和图标校验。见 [更新记录](CHANGELOG.md)。

## 第三方声明

各适配器首部的版权、参考来源和修改声明随文件保留。下列文本是补充说明，不将上游所有组件重新许可为同一许可证。

- MIT：见 [许可及署名](licenses/MIT.txt)，相应来源见米游社、森空岛适配器文件头。
- Yunzai-Kuro-Plugin：Copyright © 2024 TomyJan，见 [MPL-2.0](licenses/MPL-2.0.txt) 与 `providers/kuro.py` 的来源声明。相关源码以可编辑形式提供。
- AGPL-3.0-or-later：见 [LICENSE](LICENSE) 与上游项目声明。

安装包直接提供可编辑的 Python 源码、依赖清单与说明，无需编译。分发时应保留相应版权、许可和修改声明，并依许可提供对应源码。若修改后通过网络向用户提供服务，请按 AGPL 第 13 条向交互用户显著提供免费获取该运行版本对应源码的途径。源码不包含部署机密钥、凭据或用户数据，请勿将这些数据一起分发。
