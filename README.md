# maaend-cli

独立于 MXU 的数据驱动 MaaEnd 命令行调度与更新工具：

- **直接复用配置**：读取 `config/mxu-MaaEnd.json` 中的实例、控制器、资源、全局键位与任务选项。
- **动态解析 `interface.json`**：不硬编码任何 Pipeline 节点名，MaaEnd 更新后自动编译最新 `pipeline_override`、自动加载 `maafw/` 原生 DLL 与多 Agent（`go-service` + `cpp-algo`）。
- **命令行灵活覆写**：支持只跑指定任务（支持英文任务名或中文名）、跳过任务/前置启游、临时覆写选项。
- **内置更新**：`update` 子命令从 GitHub Releases 拉取最新版覆盖发行文件，严格保护 `config/`、`debug/`、`cache/`、`cli/`、`MaaEnd/`。

## 常用命令

在 `d:\GameScripts\MaaEnd\cli` 目录下（或在任意目录加上 `--project d:\GameScripts\MaaEnd\cli`）：

```powershell
# 1. 查看 MXU 中配置的所有实例
uv run maaend-cli instances

# 2. 查看某个实例里的任务（或 --all 查看全部可用任务）
uv run maaend-cli tasks -i "全套日常"
uv run maaend-cli tasks --all

# 3. 预览编译后的执行计划（不启动游戏、不连控制器）
uv run maaend-cli plan -i "全套日常"
uv run maaend-cli plan -i "全套日常" -t VisitFriends --dump-override

# 4. 按 MXU 实例完整挂机（含 LaunchGamePC 前置启游）
uv run maaend-cli run -i "全套日常"

# 5. 游戏已打开时，跳过启游、只跑指定几个任务（自动继承 MXU 中保存的选项）
uv run maaend-cli run -i "全套日常" --skip-pretask -t VisitFriends -t DijiangRewards -t DailyRewards
# 也支持用中文任务名、或临时覆写选项
uv run maaend-cli run -i "全套日常" --skip-pretask -t "拜访好友" --opt VisitFriendsRemark=Yes

# 6. 检查/更新 MaaEnd 本体（自动沿用 MXU 中的代理配置）
uv run maaend-cli update --check
uv run maaend-cli update
# 若 MaaEnd.exe 正在运行，可用 --force-kill 先结束进程再更新
uv run maaend-cli update --force-kill
```

> **提示**：使用 `Win32-Front` 控制器时，需要以**管理员权限**运行终端（或在 Windows 任务计划程序中勾选「使用最高权限运行」）。
