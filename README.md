# Codex Desktop 中文界面 + 中转启动加速补丁

> 非官方补丁工具，与 OpenAI 无关联。  
> **不包含、不下载、不分发任何 OpenAI 二进制文件**；只修改你自己电脑上已经安装的 Codex 副本。

## 功能

- **中文界面**：启用 Codex 自带的 zh-CN 翻译。Codex 其实内置了中文语言包，但渲染层被 Statsig gate `enable_i18n`（默认关闭）挡住；`localeOverride` 只能让原生菜单变中文。
- **启动加速**：把 Statsig 初始化截止时间从 30 秒缩短到 2 秒。国内直连 `ab.chatgpt.com` 不通时，Codex 原本要等约 30 秒才挂载聊天界面；打补丁后约 5 秒即可使用。
- **不改原 Store 应用**：工具作用于你复制出来的可写副本，原版 Codex 保持不动，随时可以回滚。

## 为什么用中转会更快

- **官方登录**：启动时要等 `account/read`、workspace routing 等云端请求；网络不通时会等到超时（约 60 秒）。
- **中转（不登录官方）**：少了认证等待，但仍有 Statsig 初始化等待（约 30 秒）；本补丁把它降到 2 秒。
- **想用官方账号**：在 CC Switch 里切回官方配置、登录并调整 VPN 即可。这时启动可能比中转慢，属于正常现象。

## 环境要求

- Windows 10 / 11
- 已从 Microsoft Store 安装 Codex Desktop（测试版本：`26.1209.2770.0`，app `26.1209.22210`）
- 运行补丁：Release 里的 `codex-zh-patcher.exe`，或 Python 3.10+
- 可选：CC Switch（管理多个中转）

## 使用步骤

### 1. 找到 Store 安装目录

```powershell
(Get-AppxPackage -Name OpenAI.Codex).InstallLocation
```

### 2. 复制到可写目录

MSIX 的 `WindowsApps` 目录是只读的，不能原地修改，需要先复制一份：

```powershell
$src = Join-Path (Get-AppxPackage -Name OpenAI.Codex).InstallLocation 'app'
$dst = "$env:LOCALAPPDATA\CodexZH\app"
robocopy $src $dst /MIR /NFL /NDL /NJH /NJS
```

`robocopy` 返回 0–7 都算成功。

### 3. 打补丁

先 dry-run 看补丁点是否匹配：

```powershell
.\codex-zh-patcher.exe --app-dir "$env:LOCALAPPDATA\CodexZH\app" --dry-run
```

确认无误后应用：

```powershell
.\codex-zh-patcher.exe --app-dir "$env:LOCALAPPDATA\CodexZH\app" --apply
```

用 Python 运行：

```powershell
python src\codex_zh_patcher.py --app-dir "$env:LOCALAPPDATA\CodexZH\app" --apply
```

### 4. 创建快捷方式

右键 `%LOCALAPPDATA%\CodexZH\app\ChatGPT.exe` → **发送到** → **桌面快捷方式**。以后用这个快捷方式启动，不要用 Store 原版。

### 5. 回滚

```powershell
.\codex-zh-patcher.exe --app-dir "$env:LOCALAPPDATA\CodexZH\app" --restore
```

回滚依赖同目录下的 `.orig` 备份（工具第一次写入前自动创建）。

## CC Switch / 中转配置

1. 在 CC Switch 添加中转供应商，填 Base URL 和 API Key。
2. 在该供应商的 Codex 配置 TOML 中，把对应 `[model_providers.xxx]` 的 `requires_openai_auth` 设为 `false`，这样不登录官方账号也能用中转。
3. 如果不想使用官方账号，退出官方登录：把 `%USERPROFILE%\.codex\auth.json` 改名备份（不要删除唯一副本）。
4. 修改 CC Switch 配置后，**从托盘完全退出再重开**，否则它内存里还是旧配置。
5. 切到中转卡启动。想用官方账号时，在 CC Switch 切回官方配置、登录、开 VPN。

> **不要**把 `%USERPROFILE%\.codex\config.toml`、`auth.json`、`~/.cc-switch/cc-switch.db` 提交到任何仓库——它们含 API Key。

## 它具体改了什么

### 中文

`webview.asar` 内的 JS：

```text
enable_i18n",!1  ->  enable_i18n",!0
```

### 启动加速

`webview.asar` 和 `app.asar` 内的 Statsig SDK：

```text
null==this._netConfig.networkTimeoutMs)return Date.now()+3e4
-> ... +2e3
```

不是改 base URL，也不是禁用网络；只是让初始化在 2 秒内失败并继续渲染。网络正常时 Statsig 通常几百毫秒就返回，不受影响。

### 完整性

Electron 会校验 ASAR 头哈希。工具在改字节后自动重算：

- 被修改文件的 `integrity.hash` 和 `blocks[]`
- ASAR 头 JSON（文件偏移 16）
- ASAR 头 SHA256
- `ChatGPT.exe` 里的 `ElectronAsarIntegrity` 值

少任何一步都会启动 FATAL。

## 常见问题

**启动还是 30 秒？**  
`--dry-run` 看 statsig 是否显示 `pattern not found`。可能是 Codex 版本变了，请提 issue 附上 Codex 版本号和 `--dry-run` 输出（不要贴配置或密钥）。

**启动 FATAL / ASAR integrity 报错？**  
用 `--restore` 回滚，确认工具和 Codex 版本匹配。

**界面还是英文？**  
i18n 的 pattern 可能变了，用 `--dry-run` 检查；同时确认启动的是副本快捷方式，不是 Store 原版。

**官方账号还能用吗？**  
可以。在 CC Switch 切到官方配置、登录、开 VPN。启动可能比中转慢，这是官方认证和云端初始化导致的。

**会上传我的数据吗？**  
不会。工具只读写本地文件，没有网络请求、没有遥测。

## 安全与隐私

- 仓库和 Release 不含任何 API Key、中转地址、`config.toml`、`auth.json`、CC Switch 数据库。
- 工具不会读取这些文件。
- 请勿在 issue 里贴密钥或完整配置。

## 免责声明

非官方项目，与 OpenAI 无关联。修改应用文件可能违反服务条款，或在 Codex 更新后失效；请自行备份、自担风险。本项目不分发 OpenAI 的二进制文件。

## License

MIT
