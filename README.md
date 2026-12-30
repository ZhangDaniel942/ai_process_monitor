# AI Process Monitor v0.8.0

macOS and Windows desktop monitor for AI-related processes, process trees, listening ports, resource usage, local services, and durable AI Agent sessions.

**English** | [简体中文](#简体中文)

## Screenshots / 界面截图

| AI Overview / AI 总览 | Process Monitor / 进程监控 |
| --- | --- |
| ![AI Overview](docs/screenshots/overview.png) | ![Process Monitor](docs/screenshots/processes.png) |
| **Agent Sessions / Agent 会话** | **Process Detail / 进程详情** |
| ![Agent Sessions](docs/screenshots/sessions.png) | ![Process Detail](docs/screenshots/process-detail.png) |

---

## English

### Features

- **AI tool overview:** grouped by tool category, with process count, CPU, memory, state, and root PID. Double-click a tool to open its process tree.
- **Sortable, resizable tables:** the AI overview table, process monitor tree, and Agent sessions table all support click-to-sort column headers and drag-resizable columns; subtle divider lines in the header mark the drag handles.
- **Supported AI tools:** Claude Code, Claude Desktop, Codex, Gemini CLI, Grok Build, Antigravity, OpenCode, OpenClaw, Hermes, Pi, Oh My Pi, MiniMax Code, Kimi Code, DeepSeek Harness, GitHub Copilot CLI, WorkBuddy, CodeBuddy CLI, ZCode and Qoder CLI (matching the apps managed by CC-Switch), plus Cursor, Windsurf, Ollama, LM Studio and other common tools.
- **Process tree:** parent/child relationships with per-process and process-group resource totals, including a **品牌 / Brand** column showing the company / app logo.
- **Process metrics:** CPU usage, RSS (resident physical memory), VSZ (virtual memory size), process state, idle duration, start time, listening ports, and full command line.
- **Idle duration:** continuous time during which a process has used less than 0.5% CPU. It is tracked per PID + process start time and persisted in SQLite, so it survives app restarts. Use it together with CPU/RSS to decide whether an AI process is safe to terminate.
- **Process detail:** double-click a process to inspect executable path, working directory, user, ports, RSS, VSZ, idle duration, and full command line; processes can also be terminated from this dialog.
- **Kill processes:** tick the checkbox next to any process (or Shift/Cmd-click to multi-select) and click **结束勾选进程** (or press Delete) to terminate them together in one confirmation; right-click a process, or use the button inside the process detail dialog, for more options. On macOS you can send SIGTERM, force-kill with SIGKILL, or terminate a process together with its child process tree; on Windows the same actions map to direct termination (no graceful signal) or ending the process tree.
- Every process is marked as a **system** or **user** process (macOS: root or reserved `_` accounts; Windows: SYSTEM, LOCAL SERVICE, NETWORK SERVICE and protected system directories), so you know before killing; system processes also trigger an extra warning.
- Every termination asks for confirmation and refuses PID 1, the monitor itself, and reused PIDs. Permission errors from processes owned by other users are reported without changing anything else.
- **Configurable refresh interval:** choose 1, 2.5 (default), 5, 10, 30, or 60 seconds from the **刷新间隔** selector in the toolbar. The setting takes effect immediately, persists across restarts, and remains in effect across menu-bar pause/resume.
- **Settings tab:** a dedicated **设置** tab between Environment and About centralizes the display language (简体中文 default / English, switches the whole UI live and persists), light/dark theme (light default, live switch), process refresh interval, pause auto refresh, close-window behavior (stay in the menu bar / system tray), and port monitor auto refresh / interval. Changes apply immediately, stay in sync with the process/port tabs and tray menu, and persist locally (macOS native preferences; Windows `%LOCALAPPDATA%\AIProcessMonitor\settings.ini`) without being uploaded. No additional runtime dependency is required and the SQLite schema and history stay compatible.
- SQLite resource history sampled every 15 seconds; keeps the most recent 7 days.
- Resource history chart with 1-hour, 6-hour, and 24-hour ranges and per-tool filtering.
- **Agent sessions:** one durable session per AI root process identity (PID + OS start time).
- Session records include start/end observation time, elapsed duration, peak CPU, peak memory, last observed CPU/memory, and peak child-process count.
- Sessions persist across app restarts. If the Agent is still running when the monitor restarts, the existing session continues instead of being duplicated.
- Existing process START/STOP events and resource history database are retained.
- **Configuration Center:** discovers important user configs (AI tools, shell, dev environment, Python, proxy and app configs) and monitors additions / modifications / deletions; supports syntax-highlighted viewing, sensitive-file redaction, in-app editing with automatic pre-save backup, version history with Diff and restore (including deleted files), backup pruning, syntax/health checks, sensitive secret detection, config relation analysis, and duplicate-config detection. macOS also monitors system files such as `/etc/hosts` (backups under `~/Library/Application Support/AIProcessMonitor/config_center`); Windows discovers roaming `%APPDATA%` configs (pip, uv, npm, Claude, Cursor), `Documents\PowerShell\profile.ps1` / OneDrive PowerShell profiles and user dotfiles, and lists Windows system files such as `C:\Windows\System32\drivers\etc\hosts` read-only without UAC elevation (backups under `%LOCALAPPDATA%\AIProcessMonitor\config_center`).
- **Environment Configuration Center:** reads the current Monitor process environment and scans common user-level sources (macOS: `~/.zshenv`, `~/.zprofile`, `~/.zshrc`; Windows: PowerShell profiles using `$env:NAME = 'value'`, `%APPDATA%` pip / uv / npm configs, `.gitconfig`, `.npmrc`, `.condarc`, `.docker\daemon.json`) plus explicitly selected project `.env` files. It groups proxies, package mirrors and developer settings, shows the effective value, source and file path, and flags duplicates / conflicts. All values are masked by default when they contain API keys, tokens, passwords or URL credentials; the scan never elevates privileges, reads SSH private keys, scans the whole disk, or modifies files.
- **Port monitor:** lists the TCP LISTEN and local UDP sockets visible to the current user, with port, protocol, bind address, process name, PID, executable path and start time. Search by port / process / PID, filter TCP / UDP, sort by port, refresh manually or with a timer, reverse-lookup a port to find the owning process, and jump from a port to its process details or to the Process Monitor. macOS uses the native `lsof` with a psutil fallback; Windows uses psutil `net_connections`. Never sudo or automatic elevation; sockets hidden by OS permissions are reported in a note (including whether the app is running as administrator on Windows).
- **HuggingFace Cache Monitor:** inspects the local HuggingFace Hub cache (default `~/.cache/huggingface/hub`, respecting `HF_HUB_CACHE` / `HUGGINGFACE_HUB_CACHE` / `HF_HOME`) with repository, revision, path, file list, size and incomplete-download details, and separately shows the HuggingFace `datasets` library Arrow cache under `~/.cache/huggingface/datasets` (respecting `HF_DATASETS_CACHE` / `HF_HOME` / `XDG_CACHE_HOME`) with entry metadata, splits, files and disk usage; supports search and can delete a whole cached repository, a datasets cache entry, a single cached file, or incomplete `.incomplete` files after explicit confirmation. Also searches public models and datasets on the HuggingFace Hub, downloads or updates a repository into the local cache with revision / allow-pattern filters, an optional session-only token, live progress and cancellation. Deletions and downloads use the standard `huggingface_hub` and `datasets` cache layouts and never request elevation.
- **Ollama Cache Monitor:** inspects the local Ollama model cache (default `~/.ollama/models`, respecting `OLLAMA_MODELS`, with `~` and environment-variable expansion). Scans `manifests/` and `blobs/` to show cached models, tags, source registry / namespace, disk usage, layers and manifest status, plus blob details for referenced blobs, orphaned blobs, incomplete `*-partial` downloads and missing blobs. Highlights size mismatches, missing or incomplete layers, malformed manifests and filesystem warnings; supports search, status filtering, copying paths / model IDs / digests and opening cache or manifest folders. Can delete a selected model's manifest and exclusive blobs after explicit confirmation while keeping blobs still referenced by other models; it never downloads models or otherwise modifies model files.
- **Usage Guide:** read-only detection of installed AI command-line tools and desktop apps on this machine, covering 20 tools: Aider, Antigravity, ChatGPT, Claude Code, Claude Desktop, Codex, Cursor, DeepSeek Harness, Gemini CLI, Gemini Desktop, GitHub Copilot CLI, Hermes, Kimi Code, LM Studio, Ollama, OpenClaw, OpenCode, Pi, Qoder CLI, and Windsurf. Use the dropdown to inspect executables, app bundles / install directories, config directories / files, and model directories (Ollama and LM Studio), along with model download commands (Ollama / LM Studio) or install-and-update commands and common commands (desktop-only apps show locations and notes only). Supports rescanning, copying paths and commands, and opening folders; it is strictly read-only, never executes commands, starts services, or modifies configuration or models.
- Platform background services in a structured table: macOS lists user/system launchd services (level, **已注册 / 运行中 / 已退出** state, inferred owning program, service name, PID, last exit status; system-level listing uses a password prompt or the native admin prompt when needed); Windows lists services read-only from the Windows service manager with level, **运行中 / 已停止 / 已暂停** state, inferred owning program, service name, PID and start type — no start/stop/modify actions and no elevation.
- **Monitor Self-Profile (in the About tab):** shows the monitor's own CPU, RSS, thread count, latest/average/P95 scan latency, scanned process count, SQLite write count/latency, and timings for collector, port lookup, tracker update/sample and UI rendering. Timings stay in bounded in-memory ring buffers; aggregated snapshots are persisted about every 60 seconds to an independent `self_profile_samples` table (7-day retention), never on every scan. The monitor's own process also appears directly in the Process Monitor list (labeled `监控自身`) with the same live process columns, even when the AI-only filter is enabled.
- **Performance and lightweight mode:** scans read only basic fields for every process and cache slow-changing details (command line, executable, working directory) keyed by PID + start time, reusing per-UID username lookups on macOS; opening process details refreshes slow fields on demand. Tracker writes are batched and unchanged sessions/idle rows are skipped. While hidden to the menu bar (macOS) or system tray (Windows) or minimized, the monitor keeps basic process and Agent session tracking at a 15-second cadence but skips summary card / menu rebuilds, port lookup, charts and auxiliary tab scans, and coalesces duplicate scan triggers. Returning to the foreground (window restore, app activation or opening the menu-bar / tray menu) requests an immediate coalesced refresh. Existing SQLite tables and history are retained.

### Metric reference

| Metric | Meaning |
| --- | --- |
| RSS | Resident Set Size — physical memory actually held in RAM |
| VSZ | Virtual memory size (address space, not necessarily physical RAM) |
| CPU % | Current CPU usage sampled at the refresh interval |
| Process State | Running, sleeping, idle, stopped, zombie, etc. |
| Idle Duration | Continuous time since the process last used at least 0.5% CPU |

### Download & install

Prebuilt packages are available on the [GitHub Releases](https://github.com/ZhangDaniel942/ai_process_monitor/releases/latest) page.

#### Windows (10/11 x64)

- `AI-Process-Monitor-v0.8.0-Windows-x64-setup.exe` — per-user installer, no administrator rights required.
- `AI-Process-Monitor-v0.8.0-Windows-x64-portable.zip` — extract and run `AI Process Monitor.exe`.

The installer places the app in `%LOCALAPPDATA%\Programs\AI Process Monitor`, creates Start-menu shortcuts, an optional desktop shortcut and an uninstaller. Uninstalling keeps `%LOCALAPPDATA%\AIProcessMonitor` (history database, configuration backups and user settings) intact. The prebuilt app bundles Python, PySide6, psutil and huggingface_hub, so no terminal or virtualenv is needed at runtime.

> **SmartScreen note:** the Windows installer and portable build are not code-signed. Windows SmartScreen may show “Windows protected your PC” on first launch; verify `SHA256SUMS` from the release page, then choose **More info → Run anyway** if you trust the download.

#### macOS (Apple Silicon arm64)

- `AI-Process-Monitor-v0.8.0-macOS-arm64.dmg`
- `AI-Process-Monitor-v0.8.0-macOS-arm64.zip`

Requirements: macOS 12 or later on Apple Silicon (arm64). The prebuilt app bundles Python, PySide6, psutil and huggingface_hub, so no terminal or virtualenv is needed at runtime.

1. Open the DMG and drag **AI Process Monitor.app** into **Applications** (or unzip the ZIP and move the app to Applications).
2. Launch the app from Applications.

> **Gatekeeper note:** the app is ad-hoc signed, not notarized with an Apple Developer ID. On first launch macOS may block an app downloaded from the internet. Open **System Settings → Privacy & Security** and click **Open Anyway**, or right-click the app and choose **Open**. You can also remove the quarantine attribute:
>
> ```bash
> xattr -dr com.apple.quarantine "/Applications/AI Process Monitor.app"
> ```
>
> To distribute a build that opens without this warning, sign it with a Developer ID certificate and notarize it.

### Run from source / upgrade

From the project root:

```bash
uv sync
uv run ai-monitor
```

The history database is retained at:

- macOS: `~/Library/Application Support/AIProcessMonitor/history.sqlite3`
- Windows: `%LOCALAPPDATA%\AIProcessMonitor\history.sqlite3`

Configuration Center backups use `config_center` under the same per-user directory. The v0.4.0 schema adds `agent_sessions` and `process_idle` using `CREATE TABLE IF NOT EXISTS`; it does not delete or replace existing tables. v0.7.0 adds an independent `self_profile_samples` table the same way, leaving existing tables, columns, indexes and history intact. v0.8.0 keeps the SQLite schema unchanged while adding Windows support.

### Build a standalone macOS app

Build a double-clickable `.app` bundle (includes Python, PySide6 and psutil; no terminal or virtualenv needed at runtime):

```bash
./packaging/build_app.sh
cp -R "dist/AI Process Monitor.app" /Applications/
```

- The app icon is rendered from the in-app brand mark by `packaging/make_icon.py` and cached in `build/AppIcon.icns`.
- Rebuild and re-copy after code changes; the app bundle does not track the source tree.
- The bundle is ad-hoc signed, which is fine for personal use on the same Mac. Distributing it to other Macs requires Developer ID signing and notarization.
- The app uses the same database path, so history, sessions, and idle-duration state survive rebuilds.
- Quit any `uv run ai-monitor` instance before launching the app so only one monitor writes samples.
- Run `./packaging/package_release.sh` after building to create the release DMG, ZIP and `SHA256SUMS` under `dist/release/`.

### Build a standalone Windows app

Run from PowerShell on Windows 10/11 x64 (requires Python 3.12 and [uv](https://docs.astral.sh/uv/)):

```powershell
uv sync --frozen
./packaging/build_windows.ps1
```

The build script renders the multi-size `build/AppIcon.ico` via `packaging/make_icon.py` and produces a PyInstaller onedir bundle at `dist\windows\AI Process Monitor\AI Process Monitor.exe`.

To create the release files, install [NSIS](https://nsis.sourceforge.io/) (`makensis.exe` on `PATH` or in the default installation folder) and run:

```powershell
./packaging/package_release.ps1 -Version 0.8.0
```

- Portable ZIP: `dist\release\AI-Process-Monitor-v<version>-Windows-x64-portable.zip`
- Per-user installer: `dist\release\AI-Process-Monitor-v<version>-Windows-x64-setup.exe`
- Installer default directory: `%LOCALAPPDATA%\Programs\AI Process Monitor`; uninstalling does not remove `%LOCALAPPDATA%\AIProcessMonitor`.
- CI also runs `"AI Process Monitor.exe" --smoke-test` with `QT_QPA_PLATFORM=offscreen` against the portable bundle and the installed copy, then silently uninstalls and verifies the data directory was preserved.

### Automated GitHub Releases

Pushing to `main` (or running the **Build and Release** workflow manually) triggers `.github/workflows/release.yml`:

1. Reads the version from `pyproject.toml` (`v<version>` tag).
2. Runs the full test suite and builds packages on a matrix of Apple Silicon `macos-26` and `windows-latest` runners. macOS produces `AI-Process-Monitor-v<version>-macOS-arm64.dmg` / `.zip` via `./packaging/package_release.sh`; Windows produces `AI-Process-Monitor-v<version>-Windows-x64-portable.zip` and `AI-Process-Monitor-v<version>-Windows-x64-setup.exe` via `./packaging/build_windows.ps1` and `./packaging/package_release.ps1` (installing NSIS when needed).
3. A single Linux release job downloads both platforms' assets, generates one unified `SHA256SUMS`, and creates or updates the GitHub Release for tag `v<version>` in `pyproject.toml` without moving the tag. Nothing is published if either platform job fails.

To publish a new version, update `version` in `pyproject.toml` (and keep the in-app version label and README download names in sync), commit, and push to `main`. A push without a version bump refreshes the existing release's assets without moving its tag. The workflow uses the built-in `GITHUB_TOKEN` (`contents: write`) and needs no extra repository secrets.

### Menu bar (macOS) / system tray (Windows)

The app lives in the macOS menu bar as a template status icon that adapts to light and dark menu bars, and in the Windows system tray as a full-color brand icon. The tray menu is modeled after [cc-switch](https://github.com/farion1231/cc-switch):

- Left-click (or double-click) the menu bar / tray icon to show the main window directly; right-click opens the menu at the pointer.
- Live status and summary lines (AI processes, tool groups, total memory, total CPU), with the active refresh interval shown.
- **打开主界面** / **立即刷新**.
- **AI 工具** submenu: one entry per running AI tool with process count, CPU, memory, and state; clicking an entry opens the process tree filtered to that tool.
- **暂停自动刷新**: stops/resumes the timer while manual refresh still works; resuming uses the configured refresh interval.
- **轻量模式（仅菜单栏运行）** on macOS / **轻量模式（仅系统托盘运行）** on Windows: hides the main window (and the Dock icon on macOS) while monitoring keeps running in the background; choose **打开主界面** or any tool entry to restore the window.
- **关闭窗口时驻留菜单栏** on macOS / **关闭窗口时驻留系统托盘** on Windows (default on, persisted): closing the main window (red button, `⌘W` / `Ctrl+W`) keeps the app running in the menu bar / system tray instead of quitting. Turn it off if closing the window should quit the app. **退出** in the tray menu always quits.
- A **隐藏到菜单栏** / **隐藏到系统托盘** button in the toolbar hides the window directly.
- Keyboard shortcuts: `⌘R` / `Ctrl+R` / `F5` refresh, `⌘F` / `Ctrl+F` focus search, `⌘W` / `Ctrl+W` close (or hide to tray), `Delete` terminate selected processes.

### Agent session semantics

- A session begins at the AI root process's OS start time when first observed.
- CPU, memory, and process-count peaks are based on the monitor's refresh observations; brief spikes between refreshes can be missed.
- A process is considered ended when a later scan no longer finds the same root PID + start-time identity.
- If an Agent exits while the monitor is closed, its end time is recorded when the monitor next observes that it is gone. This is an observation time, not an exact kernel exit timestamp.
- PID reuse is handled by pairing PID with process start time.
- Sessions are not deleted by the 7-day resource-history cleanup; session history is retained.

### Notes

- CPU percentages are based on sampling; the first sample may be zero.
- Historical resource snapshots are stored every 15 seconds and old samples are pruned after 7 days; this is independent of the UI refresh interval.
- Idle duration starts at the first observation as idle; after a monitor restart, persisted last-active timestamps are restored for processes with the same PID + start time.
- macOS privacy controls may prevent reading executable paths, working directories, usernames, or listening ports for some processes. On Windows, standard-user runs only see ports and details accessible to the current user, and some protected service fields / ports remain unavailable without administrator rights.
- The chart independently scales CPU and memory to show their trends; it is not a shared physical axis.
- The app only reads system information unless you explicitly confirm **结束进程** / **强制结束**; it never modifies launchd services on macOS or Windows services (listed read-only) on Windows. Windows system configuration files are monitored read-only and never written with UAC elevation. Network requests are only made when you click search / download in **HuggingFace 缓存**; commands shown in **Usage Guide** are copy-only references and are never executed automatically. Ollama model deletion (manifest plus exclusive blobs, keeping shared blobs), HuggingFace cache deletion (including `datasets` library cache entries) and process termination only happen after explicit confirmation. HuggingFace tokens entered in the UI are kept in memory for the current session only and are never persisted to settings; if left blank, `HF_TOKEN` / `HUGGING_FACE_HUB_TOKEN` or `hf auth login` credentials are used.

### Development

```bash
uv sync
uv run python -m ai_monitor.app
# backend + offscreen UI tests (macOS/Linux)
QT_QPA_PLATFORM=offscreen uv run python -m unittest discover -s tests -v
```

On Windows PowerShell:

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
uv run python -m unittest discover -s tests -v
```

---

<a id="简体中文"></a>

## 简体中文

macOS 与 Windows 桌面端 AI 相关进程、进程树、监听端口、资源占用、本地后台服务与持久化 Agent 会话监控工具。

### 功能特性

- **AI 工具总览：** 按工具分类汇总进程数、CPU、内存、运行状态和主进程 PID，双击任意工具可在「进程监控」中查看对应进程树。
- **统一表格交互：** AI 总览、进程监控与 Agent 会话列表均支持点击表头排序，所有列均可拖拽调整宽度，表头栏目之间的分隔线标示拖拽位置。
- **支持的 AI 工具：** Claude Code、Claude Desktop、Codex、Gemini CLI、Grok Build、Antigravity、OpenCode、OpenClaw、Hermes、Pi、Oh My Pi、MiniMax Code、Kimi Code、DeepSeek Harness、GitHub Copilot CLI、WorkBuddy、CodeBuddy CLI、ZCode、Qoder CLI（对应 CC-Switch 管理的应用），以及 Cursor、Windsurf、Ollama、LM Studio 等常见工具。
- **进程树：** 按 PID / PPID 展示父子关系与进程组资源合计，并新增「品牌」列显示对应公司 / 应用 Logo。
- **进程指标：** CPU 使用率、RSS（实际驻留物理内存）、VSZ（虚拟内存大小）、进程状态、空闲时长、启动时间、监听端口和完整命令行。
- **空闲时长：** 进程连续使用 CPU 低于 0.5% 的时长，按 PID + 进程启动时间识别并持久化到 SQLite，重启监控程序后仍可保留，方便结合 CPU / RSS 判断是否可以结束进程。
- **进程详情：** 双击进程可查看可执行文件、工作目录、用户、监听端口、RSS、VSZ、空闲时长和完整命令行，也可在详情对话框中直接结束进程。
- **结束进程：** 在「进程监控」中勾选进程前的复选框（或 Shift/Cmd 点击多选），点击 **结束勾选进程**（或按 Delete）会作为一组、一次确认后批量结束；也可以右键单个进程或使用进程详情对话框中的按钮。macOS 支持发送 SIGTERM、使用 SIGKILL 强制结束，或连同整个子进程树一起结束；Windows 上对应为直接终止进程（不发送优雅退出信号）或结束整个进程树。
- 每个进程都会标注为 **系统 / 用户** 进程（macOS 为 root 或保留的 `_` 账户；Windows 为 SYSTEM、LOCAL SERVICE、NETWORK SERVICE 及受保护系统目录），结束前可据此判断；结束系统进程时还会额外弹出警告。
- 每次结束操作都会二次确认；始终拒绝结束 PID 1、监控程序自身以及已被复用的 PID。遇到其他用户进程的权限错误时会如实提示，不会改动其他进程。
- **可配置刷新间隔：** 工具栏的 **刷新间隔** 下拉框支持 1、2.5（默认）、5、10、30、60 秒。修改后立即生效并自动保存，重启后保持；在菜单栏暂停后再恢复也会沿用已设置的间隔。
- **设置页：** 在「环境配置」与「说明」之间新增「设置」页，集中管理界面语言（默认简体中文，可切换 English 并实时生效、持久化）、配色主题（默认浅色 / 深色，实时切换）、进程刷新间隔、暂停自动刷新、关闭窗口时驻留菜单栏 / 系统托盘、端口监控自动刷新与刷新间隔等配置；与各页面及托盘菜单双向同步，修改立即生效并自动保存。设置仅保存在本机（macOS 使用系统偏好设置，Windows 保存在 `%LOCALAPPDATA%\AIProcessMonitor\settings.ini`），不会上传；不新增运行时依赖，SQLite 表结构与历史数据保持兼容。
- SQLite 资源历史每 15 秒采样一次，保留最近 7 天。
- 资源历史趋势图支持最近 1 小时、6 小时、24 小时以及按工具筛选。
- **Agent 会话：** 每个 AI 主进程身份（PID + 系统启动时间）对应一个持久化会话。
- 会话记录包含开始/结束观察时间、运行时长、峰值 CPU、峰值内存、最后观察到的 CPU/内存以及峰值子进程数。
- 会话在重启监控程序后保持持久化；如果重启时 Agent 仍在运行，已有会话会继续而不是重复创建。
- 保留已有的进程 START/STOP 事件和资源历史数据库。
- **配置中心：** 自动发现用户目录下重要配置（AI 工具、Shell、开发环境、Python、代理、应用程序配置）并监控新增 / 修改 / 删除；列表按目录层级折叠展示，显示配置名称、所属工具 Logo、所属工具、类型、目录、状态、问题数、备份与最近修改，支持搜索、统一风格的下拉筛选（分类 / 工具 / 类型 / 状态）、多选与复选框批量备份、文件夹级全选、打开所在文件夹；支持语法高亮查看、脱敏敏感文件、内置编辑并保存前自动备份、历史版本 Diff 与单文件 / 已删除文件恢复、备份清理、配置语法与健康检查、敏感信息识别、配置关联关系与重复配置识别。macOS 额外监控 `/etc/hosts` 等常用系统配置，系统文件可通过密码框或 macOS 系统密码提示写入（备份位于 `~/Library/Application Support/AIProcessMonitor/config_center`）；Windows 发现 `%APPDATA%`（pip、uv、npm、Claude、Cursor）、`Documents\PowerShell\profile.ps1` / OneDrive PowerShell 配置及用户目录下的 `.gitconfig`、`.npmrc`、`.condarc`、`.docker\daemon.json` 等，并将 `C:\Windows\System32\drivers\etc\hosts` 等系统文件仅作只读监控，不提供 UAC 提权写入（备份位于 `%LOCALAPPDATA%\AIProcessMonitor\config_center`）。
- **环境配置中心（Environment Configuration Center）：** 读取当前 Monitor 进程的环境变量，并扫描常见用户级配置（macOS：`~/.zshenv`、`~/.zprofile`、`~/.zshrc`；Windows：使用 `$env:NAME = 'value'` 的 PowerShell 配置、`%APPDATA%` 下的 pip / uv / npm 配置及 `.gitconfig`、`.npmrc`、`.condarc`、`.docker\daemon.json`），以及你明确添加的项目 `.env` / `.env.local`。按代理、镜像源、开发工具、其他分类展示配置项，给出当前生效值、来源、配置文件路径、用途以及重复 / 冲突提示；支持单独筛选、搜索，点击查看来源明细，并可直接打开配置文件或所在目录。API Key、Token、密码及含凭据的地址默认脱敏，可在详情中确认后临时显示。全程只读：不请求管理员提权、不读取 SSH 私钥、不扫描整个磁盘、不修改任何文件。
- **端口监控（Port Monitor）：** 列出当前用户可见的 TCP LISTEN 与 UDP 本地套接字，展示端口号、协议、监听地址、进程名、PID、完整可执行文件路径和启动时间；支持按端口 / 进程 / PID 搜索、TCP / UDP 筛选、按端口排序、手动或定时刷新，可输入端口反向查询占用进程，并可从端口直接打开进程详情或跳转到进程监控。macOS 优先使用系统原生 `lsof`，不可用时回退 psutil；Windows 直接使用 psutil 的 `net_connections`。全程不使用 sudo 或自动提权；因权限被系统隐藏的系统 / 其他用户端口会给出明确提示（Windows 还会提示当前是否以管理员身份运行）。
- **HuggingFace 缓存监控：** 查看本地 HuggingFace Hub 缓存（默认 `~/.cache/huggingface/hub`，支持 `HF_HUB_CACHE` / `HUGGINGFACE_HUB_CACHE` / `HF_HOME`），展示缓存仓库、修订、路径、文件列表、占用空间、最近修改与未完成下载文件；另设「datasets 缓存」子页签展示 HuggingFace `datasets` 库在 `~/.cache/huggingface/datasets`（支持 `HF_DATASETS_CACHE` / `HF_HOME` / `XDG_CACHE_HOME`）生成的 Arrow 缓存项，展示构建器、配置、版本、分片、文件列表、占用空间与最近修改；支持搜索、复制路径与打开目录，并可在明确确认后删除整个缓存仓库、单个缓存文件、datasets 缓存项、datasets 缓存文件或 `.incomplete` 未完成下载文件。支持在线搜索 HuggingFace Hub 上的公共模型与数据集（按下载量排序），按修订版本与文件过滤规则下载 / 更新到本地缓存，显示文件与字节进度并支持取消；界面输入的访问令牌仅保留在当前会话，不会写入设置或磁盘，留空时使用 `HF_TOKEN` / `HUGGING_FACE_HUB_TOKEN` 或 `hf auth login` 凭据。全程不请求管理员提权。
- **Ollama 缓存监控：** 查看本地 Ollama 模型缓存（默认 `~/.ollama/models`，支持 `OLLAMA_MODELS`，并展开 `~` 与环境变量）。扫描 `manifests/` 与 `blobs/`，展示已缓存模型、标签、来源注册表 / 命名空间、占用空间、分片与清单状态，并列出被引用 Blob、孤立 Blob、`*-partial` 未完成下载与缺失 Blob；识别大小不符、缺少分片、未完成分片、清单异常及文件系统警告。支持搜索、状态筛选、复制路径 / 模型 ID / 摘要、打开缓存或模型清单目录，并可在明确确认后删除所选模型清单及其独占 Blob（仍被其他模型引用的共享 Blob 会保留）；除此之外不会下载或修改模型文件。
- **使用指南：** 只读检测本机已安装的 AI 命令行工具与桌面应用，当前支持 Aider、Antigravity、ChatGPT、Claude Code、Claude Desktop、Codex、Cursor、DeepSeek Harness、Gemini CLI、Gemini Desktop、GitHub Copilot CLI、Hermes、Kimi Code、LM Studio、Ollama、OpenClaw、OpenCode、Pi、Qoder CLI 与 Windsurf 共 20 种工具；通过下拉框切换查看可执行文件、应用 / 安装目录、配置目录 / 配置文件与模型目录（Ollama、LM Studio），并按工具展示模型下载命令（Ollama / LM Studio）或安装与更新命令、常用操作命令（仅桌面应用时显示位置与说明）。支持重新检测、复制路径与命令、打开目录；全程只读，不会自动执行命令、启动服务或修改配置与模型。
- 以结构化表格展示平台后台服务：macOS 列出用户级与系统级 launchd 服务（级别、**已注册 / 运行中 / 已退出** 状态、所属程序、服务名、PID 与 **退出状态**，系统级按需通过密码弹窗或 macOS 原生管理员提示读取）；Windows 从系统服务管理接口只读列出服务（级别、**运行中 / 已停止 / 已暂停** 状态、所属程序、服务名、PID 与 **启动类型**），不提供启动 / 停止 / 修改操作，也不请求提权。

- **Monitor Self-Profile（位于「说明」页）：** 展示监控程序自身的 CPU、RSS、线程数、最近/平均/P95 扫描耗时、扫描进程数、SQLite 写入次数与耗时，以及采集、端口查询、Tracker 更新/采样、UI 渲染等模块耗时。耗时保存在有界内存环形缓冲中，约每 60 秒批量写入独立的 `self_profile_samples` 表（保留 7 天），不在每次扫描时落库。监控程序自身的进程也会直接显示在「进程监控」列表中（分类标注为「监控自身」），即使开启「仅显示 AI 相关进程」也会保留，并展示实时 CPU、内存、启动时间、命令行等进程列数据。
- **性能与轻量模式：** 每次扫描仅读取所有进程的基础字段，并按「PID + 启动时间」缓存命令行、可执行文件、工作目录等慢变化信息（macOS 按 UID 复用用户名解析）；打开进程详情时按需刷新慢字段。Tracker 批量写入并跳过未变化的会话 / 空闲记录。窗口隐藏到菜单栏（macOS）/ 系统托盘（Windows）或最小化时，保留 15 秒间隔的基础进程与 Agent 会话追踪，但跳过摘要卡片 / 菜单重建、端口查询、图表与辅助页扫描，并合并重复扫描请求；回到前台（窗口恢复、应用重新激活或打开菜单栏 / 托盘菜单）会立即触发一次合并后的刷新。已有 SQLite 数据表与历史数据保持不变。

### 指标说明

| 指标 | 用途 |
| --- | --- |
| RSS | 实际驻留物理内存 |
| VSZ | 虚拟内存大小（地址空间，不等于实际物理内存） |
| CPU % | 当前 CPU 使用率（按刷新间隔采样） |
| Process State | 运行、休眠等状态 |
| Idle Duration | 连续空闲时间，即连续 CPU 使用率低于 0.5% 的时长 |

### 下载与安装

预构建安装包发布在 [GitHub Releases](https://github.com/ZhangDaniel942/ai_process_monitor/releases/latest) 页面。

#### Windows（10/11 x64）

- `AI-Process-Monitor-v0.8.0-Windows-x64-setup.exe`：按用户安装的安装程序，不需要管理员权限。
- `AI-Process-Monitor-v0.8.0-Windows-x64-portable.zip`：解压后直接运行 `AI Process Monitor.exe`。

安装程序默认将应用安装到 `%LOCALAPPDATA%\Programs\AI Process Monitor`，创建开始菜单快捷方式、可选桌面快捷方式和卸载程序。卸载不会删除 `%LOCALAPPDATA%\AIProcessMonitor` 下的历史数据库、配置备份和用户设置。应用已内置 Python、PySide6、psutil 和 huggingface_hub，运行时不需要终端或虚拟环境。

> **SmartScreen 提示：** Windows 安装程序与便携版未做代码签名。首次运行从网络下载的安装包时，SmartScreen 可能显示「Windows 已保护你的电脑」；请先核对 Release 页面中的 `SHA256SUMS`，确认来源可信后点击「更多信息 → 仍要运行」。

#### macOS（Apple Silicon arm64）

- `AI-Process-Monitor-v0.8.0-macOS-arm64.dmg`
- `AI-Process-Monitor-v0.8.0-macOS-arm64.zip`

系统要求：macOS 12 及以上，Apple Silicon（arm64）。应用已内置 Python、PySide6、psutil 和 huggingface_hub，运行时不需要终端或虚拟环境。

1. 打开 DMG，将 **AI Process Monitor.app** 拖入 **Applications**（或解压 ZIP 后把应用移到 Applications）。
2. 从 Applications 启动应用。

> **Gatekeeper 提示：** 当前应用使用临时签名（ad-hoc signed），未使用 Apple Developer ID 公证。首次打开从网络下载的应用时，macOS 可能会拦截。请前往 **系统设置 → 隐私与安全性** 点击 **仍要打开**，或右键应用选择 **打开**。也可以移除隔离属性：
>
> ```bash
> xattr -dr com.apple.quarantine "/Applications/AI Process Monitor.app"
> ```
>
> 如果需要让其他人无需该提示直接打开，需要使用 Developer ID 证书签名并完成 Apple 公证。

### 从源码安装 / 升级

在项目根目录执行：

```bash
uv sync
uv run ai-monitor
```

历史数据库保存在：

- macOS：`~/Library/Application Support/AIProcessMonitor/history.sqlite3`
- Windows：`%LOCALAPPDATA%\AIProcessMonitor\history.sqlite3`

配置中心备份位于同一用户数据目录下的 `config_center`。v0.4.0 的数据库结构通过 `CREATE TABLE IF NOT EXISTS` 新增 `agent_sessions` 和 `process_idle` 表，不会删除或替换已有数据表。v0.7.0 以相同方式新增独立的 `self_profile_samples` 表，不修改已有表结构、索引或历史数据。v0.8.0 增加 Windows 支持，SQLite 表结构保持不变。

### 构建独立 macOS 应用

构建可双击打开的 `.app` 应用包（内置 Python、PySide6 与 psutil，运行时不需要终端或虚拟环境）：

```bash
./packaging/build_app.sh
cp -R "dist/AI Process Monitor.app" /Applications/
```

- 应用图标由 `packaging/make_icon.py` 根据内置品牌标识绘制，并缓存在 `build/AppIcon.icns`。
- 修改代码后需要重新构建并复制；`.app` 不会自动跟踪源码目录。
- 应用包为临时签名，适合在本机个人使用；分发到其他 Mac 需要 Developer ID 签名与 Apple 公证。
- 应用使用同一个数据库路径，因此历史数据、会话和空闲时长状态在重新构建后仍会保留。
- 启动 `.app` 前请退出所有 `uv run ai-monitor` 实例，避免多个监控实例同时写入采样数据。
- 构建后可运行 `./packaging/package_release.sh`，在 `dist/release/` 生成发布用 DMG、ZIP 与 `SHA256SUMS`。

### 构建独立 Windows 应用

在 Windows 10/11 x64 的 PowerShell 中运行（需要 Python 3.12 与 [uv](https://docs.astral.sh/uv/)）：

```powershell
uv sync --frozen
./packaging/build_windows.ps1
```

构建脚本会通过 `packaging/make_icon.py` 生成多尺寸 `build/AppIcon.ico`，并使用 PyInstaller 生成 `dist\windows\AI Process Monitor\AI Process Monitor.exe`（onedir 目录模式）。

生成发布文件需要安装 [NSIS](https://nsis.sourceforge.io/)（`makensis.exe` 位于 `PATH` 或默认安装目录），然后运行：

```powershell
./packaging/package_release.ps1 -Version 0.8.0
```

- 便携 ZIP：`dist\release\AI-Process-Monitor-v<version>-Windows-x64-portable.zip`
- 按用户安装程序：`dist\release\AI-Process-Monitor-v<version>-Windows-x64-setup.exe`
- 安装程序默认安装到 `%LOCALAPPDATA%\Programs\AI Process Monitor`；卸载不会删除 `%LOCALAPPDATA%\AIProcessMonitor`。
- CI 会使用 `QT_QPA_PLATFORM=offscreen` 对便携版和安装后的副本运行 `"AI Process Monitor.exe" --smoke-test`，随后静默卸载并验证用户数据目录仍被保留。

### GitHub 自动发布 Release

推送到 `main`（或手动运行 **Build and Release** workflow）会触发 `.github/workflows/release.yml`：

1. 从 `pyproject.toml` 读取版本号（标签 `v<version>`）；
2. 在 Apple Silicon `macos-26` 与 `windows-latest` 矩阵上分别运行完整测试并构建打包：macOS 通过 `./packaging/package_release.sh` 生成 `AI-Process-Monitor-v<version>-macOS-arm64.dmg` / `.zip`；Windows 通过 `./packaging/build_windows.ps1` 与 `./packaging/package_release.ps1` 生成 `AI-Process-Monitor-v<version>-Windows-x64-portable.zip` 和 `AI-Process-Monitor-v<version>-Windows-x64-setup.exe`（必要时自动安装 NSIS）；
3. 由单独的 Linux 发布 job 汇总两个平台的产物，生成统一的 `SHA256SUMS`，并按 `pyproject.toml` 中的版本号创建或覆盖更新标签为 `v<version>` 的 GitHub Release（不移动标签）。任一平台失败都不会发布。

发布新版本时，先更新 `pyproject.toml` 的 `version`（并同步应用内版本标签及 README 中的下载文件名），提交后推送到 `main` 即可。若版本号未变化，推送会重新构建并更新当前版本 Release 的安装包资产。工作流使用内置 `GITHUB_TOKEN`（`contents: write`），无需额外配置 Secrets。

### 菜单栏（macOS）/ 系统托盘（Windows）

应用同时驻留在 macOS 菜单栏（使用可自适应浅色和深色菜单栏的模板状态图标）与 Windows 系统托盘（使用彩色品牌图标）。托盘菜单参考 [cc-switch](https://github.com/farion1231/cc-switch)：

- 左键点击（或双击）菜单栏 / 托盘图标直接显示主界面；右键点击在光标位置弹出菜单窗口。
- 实时状态与汇总信息（AI 进程数、工具组数、总内存、总 CPU），并显示当前刷新间隔。
- **打开主界面** / **立即刷新**。
- **AI 工具** 子菜单：列出每个运行中的 AI 工具及进程数、CPU、内存和状态；点击后打开按该工具筛选的进程树。
- **暂停自动刷新**：暂停/恢复自动刷新定时器，手动刷新仍可用；恢复时使用当前设置的刷新间隔。
- **轻量模式（仅菜单栏运行）**（macOS）/ **轻量模式（仅系统托盘运行）**（Windows）：隐藏主窗口（macOS 同时隐藏 Dock 图标），监控继续在后台运行；选择 **打开主界面** 或任意工具条目可恢复窗口。
- **关闭窗口时驻留菜单栏**（macOS）/ **关闭窗口时驻留系统托盘**（Windows）（默认开启并持久化）：点击窗口关闭按钮或 `⌘W` / `Ctrl+W` 时应用继续驻留而不退出；关闭该选项后关闭窗口会退出应用。托盘菜单中的 **退出** 始终会完全退出。
- 工具栏中的 **隐藏到菜单栏** / **隐藏到系统托盘** 按钮可直接将窗口隐藏。
- 键盘快捷键：`⌘R` / `Ctrl+R` / `F5` 刷新，`⌘F` / `Ctrl+F` 聚焦搜索，`⌘W` / `Ctrl+W` 关闭（或隐藏到托盘），`Delete` 结束勾选的进程。

### Agent 会话语义

- 会话开始时间取首次观察到的 AI 主进程系统启动时间。
- CPU、内存和进程数峰值基于监控刷新采样；两次刷新之间的短暂峰值可能不会被记录。
- 当后续扫描找不到相同的「根 PID + 启动时间」身份时，认为该进程已结束。
- 如果 Agent 在监控程序关闭期间退出，结束时间会记录为监控程序下次发现其消失的时刻，而不是内核精确退出时间。
- 通过 PID 与进程启动时间配对，正确处理 PID 复用。
- 会话历史不会被 7 天资源历史清理删除，会长期保留。

### 说明

- CPU 百分比基于采样计算，首次采样可能为 0。
- 历史资源快照每 15 秒保存一次，超过 7 天的数据会自动清理；该周期与界面刷新间隔相互独立。
- 空闲时长从首次观察到空闲开始累计；监控程序重启后，相同「PID + 启动时间」的进程会恢复已持久化的最后活跃时间。
- macOS 隐私权限可能限制读取部分进程的可执行文件路径、工作目录、用户名或监听端口。Windows 普通权限运行时只能看到当前用户可访问的端口与进程信息，部分受保护服务字段 / 端口在未以管理员身份运行时不可用。
- 图表中 CPU 与内存各自独立缩放以展示趋势，并非共享同一物理纵轴。
- 除明确确认 **结束进程** / **强制结束** 外，应用只读取本机信息，不会修改 macOS launchd 服务，也不会修改 Windows 服务（Windows 服务列表仅只读展示）；Windows 系统配置文件同样只读监控，不提供 UAC 提权写入。仅在「HuggingFace 缓存」页点击搜索 / 下载时才会访问网络；「使用指南」中展示的命令仅供复制参考，不会自动执行。删除 Ollama 模型清单及其独占 Blob（保留共享 Blob）、删除 HuggingFace 本地缓存（含 Hub 与 datasets 库缓存）与结束进程均只在明确确认后执行。界面中输入的 HuggingFace 访问令牌仅保留在当前会话内存中，不会写入设置或磁盘；留空时使用 `HF_TOKEN` / `HUGGING_FACE_HUB_TOKEN` 或 `hf auth login` 凭据。

### 开发

```bash
uv sync
uv run python -m ai_monitor.app
# 后端与离屏 UI 测试（macOS/Linux）
QT_QPA_PLATFORM=offscreen uv run python -m unittest discover -s tests -v
```

Windows PowerShell：

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
uv run python -m unittest discover -s tests -v
```
