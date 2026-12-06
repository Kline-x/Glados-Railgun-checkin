<div align="center">

# GLaDOS 自动签到

<p><sub>自动完成 GLaDOS 每日签到，结果可推送到飞书、微信或手机。</sub></p>

支持 **多账号** · **浏览器扩展真实窗口签到** · **Cloudflare Turnstile 人工验证接管** · **飞书 / 钉钉 / 企微 / Discord / PushDeer / Server酱推送**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)

[快速开始](#快速开始) · [浏览器扩展（主力方案）](#-浏览器扩展主力推荐) · [Python 脚本与手动 Actions](#python-脚本与手动-actions) · [账号配置](#配置-glados_cookies) · [积分兑换](#积分兑换) · [消息推送](#消息推送) · [问题排查](#问题排查) · [常见问题](#常见问题faq)

</div>

---

> [!NOTE]
> 非官方项目，与 GLaDOS 官方无关，仅供学习与交流使用。

## 🚀快速开始

由于 GLaDOS 新版签到已接入 **Cloudflare Turnstile 人机验证**，公共云机房 IP（如 GitHub Actions）发起的纯 HTTP 请求会被拦截返回 `code=5` 并拉高账号风控。**日常自动签到请优先使用本仓库内置的浏览器扩展**：

1. 克隆或下载本仓库到本地。
2. 打开 `chrome://extensions`（Edge 为 `edge://extensions`），开启「开发人员模式」。
3. 点击「加载已解压的扩展程序」，选择仓库内的 [`extension/`](extension/README.md) 目录。
4. 在自动打开的扩展设置页点击「+ 添加账号」：
   - 主账号直接选「浏览器登录态」（无需手动复制 Cookie）；
   - 多账号可选「手动填 Cookie」。
5. 在「设置 → 远程推送」中可填入飞书 / 钉钉 / 企业微信 / Discord Webhook 地址、PushDeer 或 Server酱密钥，点击「立即签到」即可。

---

## 🧩 浏览器扩展（主力推荐）

### 方案对比

| 使用场景 | 推荐方案 | 说明 |
|---|---|---|
| 日常稳定签到（含 Cloudflare Turnstile 站点） | **浏览器扩展** | 在真实可见窗口点击官网签到按钮；遇交互验证自动置顶标签页并保留会话等待人工勾选 |
| 无 Turnstile 限制环境下的命令行调试 | Python 脚本 | 本地终端或自有住宅网络环境按需执行 `python checkin.py` |

### 版本

当前版本：`1.1.7`。

- `extension/` 目录始终是**最新源码**，适合本地加载；
- 发布包按版本号命名，例如 `glados-checkin-extension-v1.1.7.zip`；
- 升级时替换 `extension/` 目录内容，到扩展管理页点「重新加载」即可，本地账号与推送配置自动保留。

完整说明见：[`extension/README.md`](extension/README.md)

---

## 🐍 Python 脚本与手动 Actions

`.github/workflows/gladosCheck.yml` 默认仅保留 **`workflow_dispatch` 手动触发入口**（已停用定时 `schedule`，防止机房 IP 每日触发 `code=5` 污染账号风控）。如需在本地或手动触发运行，支持以下环境变量 / Repository Secrets：

| 环境变量 / Secret | 必填 | 说明 |
| --- | :---: | --- |
| `GLADOS_COOKIES` | **是** | 账号列表，推荐 JSON 数组格式，也兼容旧版 `&` 或换行分隔字符串 |
| `GLADOS_DOMAINS` | 否 | 默认目标域名列表（逗号分隔），未在账号 JSON 指定 `origin` 时生效，默认 `glados.cloud` |
| `NOTIFY_WEBHOOK_URL` | 否 | 飞书 / 钉钉 / 企业微信 / Discord / 通用 Webhook URL，见[消息推送](#消息推送) |
| `NOTIFY_WEBHOOK_TYPE` | 否 | `auto`（默认，按 URL 自动识别） / `feishu` / `dingtalk` / `wecom` / `discord` / `generic` |
| `PUSHDEER_SENDKEY` | 否 | PushDeer 推送密钥，见[消息推送](#消息推送) |
| `SERVERCHAN_SENDKEY` | 否 | Server酱 推送密钥，见[消息推送](#消息推送) |
| `GLADOS_EXCHANGE_PLAN` | 否 | `plan100` / `plan200` / `plan500`（默认关闭，不自动兑换），见[积分兑换](#积分兑换) |
| `GLADOS_USER_AGENT` | 否 | 全局默认浏览器 User-Agent（未配置账号级 `user-agent` 时使用） |
| `GLADOS_VERBOSE` | 否 | `true` / `1` / `yes` 输出详细日志 |

---

## 🔧配置 GLADOS_COOKIES

推荐使用 **JSON 数组**，每个账号一个对象，仅允许下面四个字段：

```json
[
  {
    "name": "大号",
    "origin": "glados.cloud",
    "cookie": "gld:sess=...; gld:sess.sig=...",
    "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) ... Safari/537.36"
  },
  {
    "name": "小号",
    "origin": "railgun.info",
    "cookie": "koa:sess=...; koa:sess.sig=..."
  }
]
```

| 字段 | 必填 | 说明 |
| --- | :---: | --- |
| `cookie` | **是** | 完整 Cookie；新站建议同时包含 `gld:sess` 与 `gld:sess.sig` |
| `name` | 否 | 备注名；填了日志显示 `🍪[1:大号]`，不填显示 `🍪[1]` |
| `origin` | 否 | 该账号所属域名（如 `glados.cloud`）；不填则使用 `GLADOS_DOMAINS`（默认 `glados.cloud`） |
| `user-agent` | 否 | 提取 Cookie 时浏览器的 User-Agent，建议填写以避免首包触发设备不一致 |

**要点**

- JSON 模式下字段名固定，出现未知字段会报错退出（退出码 `1`）。
- 重复 Cookie 会自动去重，不会重复签到。
- 向下兼容旧版 `&` 或换行分隔的纯 Cookie 字符串格式。

**如何获取**

签到页按 `F12` → `Network` → 刷新 → 选中任一请求 → `Request Headers`，复制 `Cookie` 与 `User-Agent` 的完整值。

---

## 🎁积分兑换

设置 `GLADOS_EXCHANGE_PLAN` 后才执行，且**仅在签到成功或重复签到、并且当前总积分达到档位要求时**才会发起兑换请求（积分不足自动跳过，不会产生报错）。

| 档位 | 消耗积分 | 获得天数 |
| --- | :---: | :---: |
| `plan100` | 100 | 10 天 |
| `plan200` | 200 | 30 天 |
| `plan500` | 500 | 100 天 |

---

## 📣消息推送

| 后端 | Secret / 环境变量 | 说明 |
| --- | --- | --- |
| Webhook（飞书 / 钉钉 / 企微 / Discord） | `NOTIFY_WEBHOOK_URL` | 群机器人自定义 Webhook 地址（`NOTIFY_WEBHOOK_TYPE` 默认 `auto` 自动识别，并校验平台业务返回码） |
| PushDeer | `PUSHDEER_SENDKEY` | [pushdeer.com](https://www.pushdeer.com/product.html) 客户端内获取 pushkey |
| Server酱 | `SERVERCHAN_SENDKEY` | [sct.ftqq.com](https://sct.ftqq.com/) 微信扫码获取 SendKey |

各渠道可单独或同时配置（同时配置时都会发送，任一成功即视为成功）；都不配则跳过推送，不影响签到。

### 推送效果（Python 与浏览器扩展逐字一致）

```text
GLaDOS 签到 · 成功 1 · 失败 1 · 重复 1
#1  大号  ✅ 签到成功  glados.cloud  获得 20 积分 · 剩余 48 天 · 总 409 积分
#2  小号  🔄 重复签到  railgun.info  获得 0 积分 · 剩余 23 天 · 总 528 积分
#3  账号3  🔴 签到失败  glados.cloud  获得 0 积分 · 剩余 None 天 · 总 None 积分
```

账号名列只在**多账号且至少一个配置了名称**时出现。

---

## 🔍问题排查

| 日志片段 | 原因与处理 |
| --- | --- |
| `Cloudflare Turnstile 验证未通过 (code=5, ...)` / HTTP `403` `429` `503` | Cloudflare 人机验证拦截，纯 HTTP 脚本无法在无真实浏览器环境下通过 → **改用 `extension/` 浏览器扩展**，并将代理软件中 `glados.cloud` / `challenges.cloudflare.com` 设为直连（若网络可达） |
| `设备平台不匹配 (loginDevice=…)` | 请求 UA 与登录设备不一致 → 未指定自定义 UA 时会自动按 `loginDevice` 切换重试一次；建议直接配置提取 Cookie 时的 `user-agent` |
| `签到被拒：please checkin via …` | 签到域名与账号实际所属站点不符 → 检查账号的 `origin` 或 `GLADOS_DOMAINS` |
| `无权限 (code=-2)` | Cookie 已失效 → 重新登录站点复制最新 `gld:sess` 与 `gld:sess.sig` |
| `[REDACTED]` | 日志自动脱敏标记，Cookie、Bearer Token 及 Webhook 密钥已被安全替换 |

---

## ❓常见问题（FAQ）

<details>
<summary><strong>Q：为什么停用了 GitHub Actions 定时任务？</strong></summary>

GLaDOS 新版签到已强制校验 Cloudflare Turnstile。GitHub Actions 使用公共数据中心 IP，定时运行不仅会因 `code=5` 失败，还会拉高同账号会话的风控等级，导致本机浏览器也频繁弹出交互验证。日常签到请使用 [`extension/`](extension/README.md) 浏览器扩展。

</details>

<details>
<summary><strong>Q：在本地浏览器用扩展签到为什么有时也会看到 Turnstile 验证框？</strong></summary>

当网络出口走了共享代理节点时，Cloudflare 可能要求一次交互式勾选。本扩展默认在前台打开签到窗口，检测到验证框时会自动置顶标签页、发送桌面通知并保留页面（不提前移除 Cookie 注入规则），你在页面中手动勾选一次即可自动继续完成签到。

</details>

<details>
<summary><strong>Q：多账号时怎么区分日志是哪个账号？</strong></summary>

不填 `name` 时按顺序显示 `🍪[1]`、`🍪[2]`；填了 `name` 则显示 `🍪[1:大号]`、`🍪[2:小号]`，序号与推送总结里的 `#1` `#2` 对应。

</details>

<details>
<summary><strong>Q：「重复签到」算成功还是失败？</strong></summary>

算正常结果。表示当天已签过（`code=1` 或 `repeated=true`），总结里单独计数为「重复」，不计入失败。

</details>

<details>
<summary><strong>Q：签到失败会让脚本返回非 0 退出码吗？</strong></summary>

**配置错误**（未填 Cookie、JSON 格式非法、含未知字段）会以退出码 `1` 结束并发送告警推送；**业务层失败**（如 `code=-2`、`code=5`、网络波动）记录失败详情并推送通知，进程以退出码 `0` 正常结束。

</details>

<details>
<summary><strong>Q：可以本地运行 Python 脚本与测试吗？</strong></summary>

可以：

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
export GLADOS_COOKIES='[{"cookie":"gld:sess=...; gld:sess.sig=..."}]'
python checkin.py
```

</details>

---

## 📁文件结构

```text
.
├── checkin.py                    # Python 签到主程序（账号解析 / API / 兑换 / 多通道推送）
├── logging_config.py             # 日志配置（北京时间、短标签对齐、凭证与 Webhook 脱敏）
├── requirements.txt              # Python 依赖
├── tests/test_checkin.py         # Python 单元测试套件
├── extension/                    # Chrome / Edge 浏览器扩展（MV3 主力签到方案 + Node 测试集）
└── .github/workflows/
    └── gladosCheck.yml           # 手动触发调试工作流（workflow_dispatch）
```

---

## 📄声明

- 不保证稳定运行，接口与风控策略可能随时调整。
- 只调用网页端公开流程，不破解、不绕过、不自动代点人机验证码；遇到交互式验证需由使用者本人在可见窗口手动完成。
- 使用风险自负；因使用本工具导致的账号风控、限权或封禁由使用者自行承担。
- 本项目以 [MIT](LICENSE) 发布。
