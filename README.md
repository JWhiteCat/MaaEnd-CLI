# maaend-cli

独立于 MXU 的数据驱动 MaaEnd 命令行调度与更新工具：

- **直接复用配置**：读取 `config/mxu-MaaEnd.json` 中的实例、控制器、资源、全局键位与任务选项。
- **动态解析 `interface.json`**：不硬编码任何 Pipeline 节点名，MaaEnd 更新后自动编译最新 `pipeline_override`、自动加载 `maafw/` 原生 DLL 与多 Agent（`go-service` + `cpp-algo`）。
- **命令行灵活覆写**：支持只跑指定任务（支持英文任务名或中文名）、跳过任务/前置启游、临时覆写选项。
- **内置更新**：`update` 子命令从 GitHub Releases 拉取最新版覆盖发行文件，严格保护 `config/`、`debug/`、`cache/`、`MaaEnd-CLI/`、`MaaEnd/`。

## 常用命令

将本仓库放在 MaaEnd 安装目录下的 `MaaEnd-CLI/` 子目录中（或通过 `--root <MaaEnd目录>` 指定安装根目录），在 `MaaEnd-CLI` 目录下运行（或在任意目录加上 `--project <MaaEnd-CLI目录>`）：

```powershell
# 1. 查看 MXU 中配置的所有实例（含实例 ID）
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

> **提示**：
> - 使用 `Win32-Front` 控制器时，需要以**管理员权限**运行终端（或在 Windows 任务计划程序中勾选「使用最高权限运行」）。
> - 使用 `Win32` / `CloudWeb`（`MaaEnd.CloudShell`）等桌面窗口控制器时，必须在**交互式桌面会话**中运行（如普通终端、计划任务交互会话或 `windows-mcp`）；无桌面会话（如 Session 0 / 无头环境）下无法枚举到目标窗口。

## 进阶用法：自动化调度与联调排障

### 1. 直接调用 `.venv` 入口与编码/快速失败参数

在脚本或自动化工具中可直接调用虚拟环境中的 `.\.venv\Scripts\maaend-cli.exe`（省去 `uv run` 启动开销）。为避免重定向日志或传入中文实例名时出现 GBK 编码问题，推荐显式开启 UTF-8，并通过 `maaend-cli instances` 查到的**实例 ID** 指定实例：

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

# 在 MaaEnd-CLI 目录下，游戏或云终末地（MaaEnd CloudShell）已登录在场时，单跑指定任务并在首个错误处立即中止
.\.venv\Scripts\maaend-cli.exe run `
  -i <实例ID> `
  -t AutoMission `
  --skip-pretask `
  --stop-on-error
```

- `--skip-pretask`：跳过启游等前置任务，适合窗口已打开时逐个验证或连续补跑任务。
- `--stop-on-error`：任意任务失败后立即停止并向进程返回非 0 退出码，便于逐项排障与脚本判错。
- 若需临时切换控制器或资源，可追加 `--controller CloudWeb --resource 官服`。

### 2. PowerShell 后台运行、日志重定向与退出码回收

对耗时较长的任务（如全套日常或 `AutoMission`），推荐用隐藏窗口后台启动并把标准输出/错误重定向到日志文件，通过缓存 `$p.Handle` 确保 `$p.ExitCode` 不为 `$null`，结束后写入 `.done` 标记文件：

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$cliDir = "<MaaEnd-CLI目录>"
$p = Start-Process -FilePath (Join-Path $cliDir ".venv\Scripts\maaend-cli.exe") `
    -ArgumentList @("run", "-i", "<实例ID>", "-t", "AutoMission", "--skip-pretask", "--stop-on-error") `
    -WorkingDirectory $cliDir `
    -RedirectStandardOutput ".\run.out.log" `
    -RedirectStandardError ".\run.err.log" `
    -WindowStyle Hidden -PassThru
$null = $p.Handle
$p.WaitForExit()
$code = if ($null -ne $p.ExitCode) { $p.ExitCode } else { 1 }
Set-Content -Path ".\run.done" -Value "EXIT=$code"
```

### 3. 运行日志与排障定位

`maaend-cli run` 会自动按控制器加载对应资源层（例如 `CloudWeb` 依次加载 `resource` → `resource_cloud` → `resource_cloud_web`）并拉起 `go-service.exe` 与 `cpp-algo.exe`。遇到失败或卡死时，按以下顺序查看 MaaEnd 安装目录下的调试产物：

- `<MaaEnd目录>\debug\go-service.log`：Go Agent 日志（如 `AutoMissionMatchQuest` 任务/步骤匹配、`AutoMissionExecuteQuest` 坐标与节点分发、`AutoFight`、`PuzzleSolver` 识别明细）。
- `<MaaEnd目录>\debug\maafw.log`：MaaFramework 底层执行日志（节点流转、`TemplateMatch` 得分、OCR 识别结果与框选坐标、识别超时节点名）。
- `<MaaEnd目录>\debug\on_error\*.png`：节点识别超时或执行出错时自动保存的现场截图。

### 4. 复用 `.venv` 的 MaaFW Python 环境做辅助操作与离线校验

`MaaEnd-CLI\.venv\Scripts\python.exe` 已安装 MaaFramework Python 绑定，适合在 `maaend-cli` 之外做轻量级辅助排障（调用前需设置 `MAAFW_BINARY_PATH=<MaaEnd目录>\maafw`，且 `Library.open(...)` 需传入 `pathlib.Path` 对象）：

#### 离线校验资源包加载（无需启动游戏）

修改 `resource/` 或 `resource_cloud_web/` 下的管线后，可在 `MaaEnd-CLI` 目录下用 `.\.venv\Scripts\python.exe` 快速验证全部资源层能被 MaaFW 正常合并加载且关键节点存在：

```python
import os
from pathlib import Path

rt = Path("..").resolve()  # MaaEnd 安装根目录
os.environ["MAAFW_BINARY_PATH"] = str(rt / "maafw")
from maa.library import Library
from maa.resource import Resource

Library.open(rt / "maafw")

res = Resource()
assert res.post_bundle(rt / "resource").wait().succeeded
assert res.post_bundle(rt / "resource_cloud").wait().succeeded
assert res.post_bundle(rt / "resource_cloud_web").wait().succeeded
print("Loaded nodes:", len(res.node_list))
```

#### 连接 `CloudWeb` 窗口截屏与前置辅助操作

可直接使用 `Win32Controller`（`PrintWindow` + `PostMessage`）绑定 `MaaEnd.CloudShell` 窗口，用于：
- **现场截屏**：调用 `ctrl.post_screencap().wait()` 读取 `ctrl.cached_image`（BGR 格式 `720×1280`）保存 PNG，排查识别失败或卡点；
- **配合 `Tasker` 做任务前置切换**：如在调用 `maaend-cli run -t AutoMission` 前，绑定 `Resource` + `Win32Controller` 打开任务面板、用 OCR 翻页定位并点击「开始追踪」，再执行 `SceneAnyEnterWorld` 回到大世界；
- **临时脱困或按键/拖拽验证**：通过 `post_click`、`post_click_key`、`post_key_down/up`、`post_swipe` 或 `post_touch_down(x, y, contact, pressure)` / `post_touch_move(x, y, contact, pressure)` / `post_touch_up(contact)` 进行针对性验证（注意 Python 绑定中触控坐标在前、`contact` 和 `pressure` 在后）。

```python
import os
from pathlib import Path

rt = Path("..").resolve()  # MaaEnd 安装根目录
os.environ["MAAFW_BINARY_PATH"] = str(rt / "maafw")
from maa.library import Library
from maa.toolkit import Toolkit
from maa.controller import Win32Controller
from maa.define import MaaWin32ScreencapMethodEnum, MaaWin32InputMethodEnum

Library.open(rt / "maafw")
win = [w for w in Toolkit.find_desktop_windows() if w.class_name == "MaaEnd.CloudShell"][0]
ctrl = Win32Controller(
    hWnd=win.hwnd,
    screencap_method=MaaWin32ScreencapMethodEnum.PrintWindow,
    mouse_method=MaaWin32InputMethodEnum.PostMessage,
    keyboard_method=MaaWin32InputMethodEnum.PostMessage,
)
assert ctrl.post_connection().wait().succeeded
assert ctrl.post_screencap().wait().succeeded
print("Captured frame:", ctrl.cached_image.shape)
```
