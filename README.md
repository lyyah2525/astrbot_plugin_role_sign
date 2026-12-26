<a id="readme-top"></a>

<!-- PROJECT LOGO -->
<div align="center">
  <a href="https://github.com/lyyah2525/astrbot_plugin_role_sign">
    <img src="logo.png" alt="多社区角色签到：双角色与签到徽章" width="112" height="112">
  </a>
  <h1>多社区角色签到</h1>
  <p>在 AstrBot 私聊里管理多个游戏账号，只为你选中的角色签到。</p>
  <p>
    <a href="https://github.com/lyyah2525/astrbot_plugin_role_sign/releases/latest"><img alt="最新正式版" src="https://img.shields.io/github/v/release/lyyah2525/astrbot_plugin_role_sign?style=flat-square&amp;label=Release&amp;color=6759D9"></a>
    <a href="https://github.com/lyyah2525/astrbot_plugin_role_sign/actions/workflows/tests.yml"><img alt="主分支测试" src="https://img.shields.io/github/actions/workflow/status/lyyah2525/astrbot_plugin_role_sign/tests.yml?branch=main&amp;style=flat-square&amp;label=Tests"></a>
    <a href="https://github.com/lyyah2525/astrbot_plugin_role_sign/issues"><img alt="待处理问题" src="https://img.shields.io/github/issues/lyyah2525/astrbot_plugin_role_sign?style=flat-square&amp;label=Issues&amp;color=3976C4"></a>
    <a href="LICENSE"><img alt="AGPL-3.0-or-later" src="https://img.shields.io/badge/License-AGPL--3.0--or--later-226E62?style=flat-square"></a>
  </p>
  <p><strong><a href="#快速开始">快速开始 »</a></strong></p>
  <p>
    <a href="https://github.com/lyyah2525/astrbot_plugin_role_sign/releases/latest">下载安装包</a> ·
    <a href="docs/commands.md">完整命令</a> ·
    <a href="docs/configuration.md">管理员配置</a> ·
    <a href="docs/faq.md">常见问题</a>
  </p>
</div>

<!-- TABLE OF CONTENTS -->
<details>
  <summary>目录</summary>
  <ol>
    <li><a href="#项目介绍">项目介绍</a>
      <ul>
        <li><a href="#支持的社区与游戏">支持的社区与游戏</a></li>
        <li><a href="#技术栈">技术栈</a></li>
      </ul>
    </li>
    <li><a href="#快速开始">快速开始</a>
      <ul>
        <li><a href="#安装与更新">安装与更新</a></li>
        <li><a href="#第一次签到">第一次签到</a></li>
      </ul>
    </li>
    <li><a href="#使用示例">使用示例</a></li>
    <li><a href="#安全与隐私">安全与隐私</a></li>
    <li><a href="#版本与反馈">版本与反馈</a></li>
    <li><a href="#参与贡献">参与贡献</a></li>
    <li><a href="#开源许可与致谢">开源许可与致谢</a></li>
  </ol>
</details>

<!-- ABOUT THE PROJECT -->
## 项目介绍

**多社区角色签到** 是一款 AstrBot 插件，把米游社、森空岛和库街区的每日游戏签到集中到一个私聊里。你可以分别绑定各个社区的账号，也可以在同一社区绑定多个账号，不必每天切换 App 逐一签到。

绑定账号后，插件会列出游戏角色，**只为你选中的角色签到**。新发现的角色不会自动加入名单，失效后重新出现的角色也需要重新选择。

每个账号都能单独设置签到时间。例如，主号可以每天早上自动签到，小号则只在需要时手动签到。两种方式共用当天的签到记录，避免重复提交。你可以在私聊里查看签到结果和奖励明细，也可以只接收异常通知。

### 支持的社区与游戏

| 社区 | 绑定方式 | 支持的游戏 | 功能 |
| :--- | :--- | :--- | :--- |
| 米游社 | 本人 App 扫码 | 原神、崩坏：星穹铁道、绝区零、崩坏学园2、崩坏3、未定事件簿 | 查角色、手动及定时签到 |
| 森空岛 | 本人 App 扫码 | 明日方舟、明日方舟：终末地 | 查角色、手动及定时签到 |
| 库街区 | [管理员局域网 HTTPS 页面或部署机终端](docs/kuro.md) | 战双帕弥什、鸣潮 | 查角色、手动及定时签到 |
| 塔吉多 | [部署机终端导入](docs/kuro.md) | 幻塔、异环 | **仅查角色** |

**库街区需要本人账号的有效 Token。** 获取方式可参考第三方项目 [Kuro_login][kuro-login]，已有 Token 请直接看[绑定指南](docs/kuro.md)。重新登录可能使手机 App 或插件原有的登录状态失效。

表中列出的是已实现的功能，不代表每款游戏都经过真实账号验证。插件不执行论坛任务、模拟器操作或额外的账号级社区打卡。

### 技术栈

[AstrBot][astrbot] · Python · SQLite · HTTPX · aiohttp · Fernet。运行依赖见 [requirements.txt](requirements.txt)。

<p align="right"><a href="#readme-top">返回顶部 ↑</a></p>

<!-- GETTING STARTED -->
## 快速开始

适用于 AstrBot `>=4.30.0,<5`，离线测试环境为 Python 3.12、AstrBot 4.30.5。消息适配器需能稳定识别私聊发送者；扫码登录还需支持图片消息。

### 安装与更新

在 AstrBot WebUI 的插件管理中任选一种方式安装：

| 方式 | 操作 |
| :--- | :--- |
| 插件市场 | 搜索「多社区角色签到」，核对作者为 `Lyyah` 后安装。 |
| GitHub 仓库 | 选择从仓库安装，填写 `https://github.com/lyyah2525/astrbot_plugin_role_sign`。 |
| ZIP 文件 | 从 [Releases][releases] 的 **Assets** 下载 `astrbot_plugin_role_sign-v1.5.4.zip`，直接上传，不要选 `Source code` 或源码测试包。 |

**更新已有插件**：先停用插件，备份数据、配置和对应密钥，再保留原数据目录更新同名插件。无需解绑，也不要重复安装。详见[配置与升级](docs/configuration.md)。

### 第一次签到

启用插件后，**私聊**机器人发送 `/社签` 查看帮助。下面以米游社为例，每次发送一条命令。若修改过 AstrBot 唤醒前缀，请替换 `/`。

1. **绑定账号**：发送 `/社签 绑定 米游社`，在 3 分钟内用本人 App 扫码授权。
2. **查看编号**：发送 `/社签 账号`，再发 `/社签 角色 A1`。把示例中的 `A1`、`R1` 换成实际编号，不要填 UID。
3. **决定是否定时**：新账号首次选角默认开启定时。全新安装的默认时间是北京时间 **08:30**，实际设置用 `/社签 设置` 查看。**只想手动签到，请在选角前发送 `/社签 自动 A1 关`。**
4. **保存名单**：发送 `/社签 选择 A1 R1`。绑定、刷新、选角和修改时间都不会立即签到。
5. **立即签到**：发送 `/社签 签到 A1 R1`，只签已选的 `R1`。之后可用 `/社签 记录 A1` 查看今天的本地结果。

<p align="right"><a href="#readme-top">返回顶部 ↑</a></p>

<!-- USAGE EXAMPLES -->
## 使用示例

**保留原名单，再加一个角色**：用 `添加`。如果改用 `选择`，会把原名单整个替换掉。多个角色编号之间用空格分隔。

| 目标 | 私聊命令 |
| :--- | :--- |
| 替换名单，只保留 R1、R2 | `/社签 选择 A1 R1 R2` |
| 在原名单上追加 R3 | `/社签 添加 A1 R3` |
| 撤销 R1 的签到授权 | `/社签 移除 A1 R1` |
| 现在签到，仅限 A1 的已选角色 | `/社签 签到 A1` |
| 将 A1 改为每天 09:30 签到 | `/社签 自动 A1 开 09:30` |
| 查看本人所有账号的定时计划 | `/社签 自动` |
| 查看 A1 近 7 天的签到汇总 | `/社签 记录 A1 7天` |
| 重新授权原账号，保留有效选角 | `/社签 重登 A1` |

解绑或角色失效后编号会补位，命令按最新编号执行。选择、添加、移除直接保存。**仅清空、解绑和批量开启自动签到**需要在原私聊 60 秒内直接回复 `确认` 或 `取消`。

[完整命令与编号规则](docs/commands.md) · [通知和定时配置](docs/configuration.md) · [排错与诊断码](docs/faq.md)

<p align="right"><a href="#readme-top">返回顶部 ↑</a></p>

<!-- SECURITY -->
## 安全与隐私

本插件为非官方项目，社区接口与授权策略可能变化，请遵守各平台规则。登录凭据加密保存，但数据库并非整体加密。请只在可信主机部署，不要将局域网绑定页面暴露到公网。

不要把 Token、Cookie、验证码、二维码或临时链接发到聊天或 Issue。涉及凭据泄漏或越权的问题，请按[安全说明](SECURITY.md)私下报告。

<!-- ROADMAP & CONTACT -->
## 版本与反馈

AstrBot 插件 v1.5.4 · 插件作者：Lyyah · [更新记录](CHANGELOG.md) · [已知问题与建议][issues]

遇到异常，请先查阅[常见问题](docs/faq.md)。仍未解决时，可[报告问题][bug]或[提出功能建议][feature]。

<!-- CONTRIBUTING -->
## 参与贡献

1. Fork [本仓库][repo]，从 `main` 创建分支。
2. 修改代码或文档。涉及功能变更时，请补充使用模拟数据的测试，并按[离线测试说明][testing]验证。
3. 提交 Pull Request，说明改动原因、影响范围和测试结果。不要附带真实账号数据。

<!-- LICENSE & ACKNOWLEDGMENTS -->
## 开源许可与致谢

本项目采用 [AGPL-3.0-or-later](LICENSE)。分发时请保留[上游声明和第三方许可](NOTICE.md)。通过网络向用户提供服务时，请向用户提供与运行版本对应的完整源码。

- [AUTO-MAS][auto-mas]：本插件改编所用的社区协议代码。
- [AstrBot][astrbot]：插件运行框架与管理界面。
- [Best-README-Template][template]：本页布局参考。

<p align="right"><a href="#readme-top">返回顶部 ↑</a></p>

<!-- MARKDOWN LINKS -->
[repo]: https://github.com/lyyah2525/astrbot_plugin_role_sign
[releases]: https://github.com/lyyah2525/astrbot_plugin_role_sign/releases
[issues]: https://github.com/lyyah2525/astrbot_plugin_role_sign/issues
[bug]: https://github.com/lyyah2525/astrbot_plugin_role_sign/issues/new?template=bug.yml
[feature]: https://github.com/lyyah2525/astrbot_plugin_role_sign/issues/new?title=%5BFeature%5D%20
[testing]: https://github.com/lyyah2525/astrbot_plugin_role_sign/blob/main/tests/README.md
[kuro-login]: https://github.com/mxyooR/Kuro_login
[auto-mas]: https://github.com/AUTO-MAS-Project/AUTO-MAS
[astrbot]: https://github.com/AstrBotDevs/AstrBot
[template]: https://github.com/othneildrew/Best-README-Template
