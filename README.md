# agent-desk

面向 Codex 和 Claude Code 的本地工单与协作工具，支持会话交接、依赖管理、后台任务、技能路由与验收记录。

[macOS 与 Linux 安装指南](docs/PLATFORMS.md)涵盖安装、定时巡查和真实后台任务验证。需要 Git 和 Python 3.12 或更高版本。先在仓库根目录执行 `python3 tools/install.py` 预览，确认路径后执行 `python3 tools/install.py --apply`。验收依次选择 DESK_ACCEPT_BIN、PATH 中的 codex-accept 和仓库内置版本。

[双客户端共享流程](docs/SHARED_WORKFLOW.md)适用于使用同一个 Desk 数据目录的 Codex 与 Claude Code。已认领工单的执行、验收、报告、释放和结束操作会核对会话。认领过期后，可由其他会话重新认领。交接时保留验收记录，等待接手方重新认领。后台任务或验收未结束时不能转移认领。未认领的旧工单仍兼容原有命令。此机制用于协作，无法阻止直接运行 shell 命令、使用相同标识或另建同内容工单。

Claude Code 在 SessionStart 提供 CLAUDE_ENV_FILE 时写入会话标识。Codex 读取 CODEX_SESSION_ID 或 CODEX_THREAD_ID。手动指定身份时在同一个终端先执行 `export DESK_SESSION_ID=唯一会话标识`，后续命令保持一致。仅传给 claim 的 --session 不会修改父终端环境。未识别的普通终端共用 default。MCP 的独立进程在没有会话标识时会生成临时标识。重启这类进程后请先用 desk show 检查工单，等待旧认领到期并确认任务已停止后再认领。跨客户端使用时优先用当前会话终端。用户可通过任一客户端回答待决问题，答复不会转移工单。

[拆分与验收工单](docs/ACCEPTANCE.md)介绍 `desk add --parent/--needs/--check`、`desk plan`、`desk accept` 和 `desk checks`，含可在临时库复现的示例。

需要 Python 3.12。无需安装依赖：直接运行仓库中的 `bin/desk`，或自行将该目录加入 PATH。数据默认保存在 `~/agent-desk/state`，可用 `DESK_HOME` 指定；`DESK_NOW` 可指定带时区的 ISO 8601 时间供测试使用。

命令：`add`、`show`、`list`、`history`、`ask`、`answer`、`report`、`claim`、`handoff`、`release`、
`log`、`done`、`drop`、`brief`、`project add/list`、`focus`、`park`、`unpark`、
`hold add/list/lift/on`。使用 `bin/desk <命令> --help` 查看参数、`run`、`jobs`。

| 命令 | 作用 |
|---|---|
| `desk history [--project P] [--limit N] [--all] [--json]` | 按结束时间倒序查看已结束的工单，默认 20 条 |

`desk list` 默认只列未结束的工单，`--all` 含已结束的；只看已结束的用 `desk history`。
history 的日期使用本地时区；`--limit N` 须 ≥ 1，`--all` 不限条数。
`--json` 输出含 id、project、title、stage、ended_at 的数组，仍遵守条数限制。

修改工单标题或项目：`bin/desk edit <工单> [--title 新标题] [--project 新项目]`（至少指定一个选项）。

Claude Code hook 配置示例（将路径换成本仓库的绝对路径，自行决定是否配置）：

```json
{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"/path/to/agent-desk/bin/desk hook session-start"}]}],"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"/path/to/agent-desk/bin/desk hook pre-bash"}]}]}}
```

macOS 通过 launchd 托管后台任务。Linux 使用用户级 systemd，默认内存上限为 3G。

```sh
bin/desk run T-0001 --name build -- make test
bin/desk run T-0001 --no-wait -- python3 long_task.py
bin/desk jobs T-0001
```

默认等待任务结束；`--no-wait` 立即返回单元名和日志目录。日志默认保存在
`~/.local/state/agent-desk/logs/<项目>/<工单>/`，可用 `DESK_LOG_ROOT` 更改。
任务结束后写回退出码，失败或显式使用 --notify 时触发通知。list、show、brief 和会话启动 hook 会检查后台服务状态。可通过 DESK_LAUNCHCTL、DESK_SYSTEMD_RUN、DESK_SYSTEMCTL 和 DESK_NOTIFY_SEND 指定对应程序。

Memory 维护命令：

```sh
bin/desk memory-lint /path/to/memory/entry.md
bin/desk memory-check --root /path/to/projects --report-dir /path/to/reports
bin/desk hook post-write
```

`memory-lint` 检查指定条目或索引；`memory-check` 扫描各项目的 memory，生成每日报告，
并在有问题或归档候选时创建或更新周检工单。归档候选仅供观察，不会移动文件。
省略参数时，扫描 `~/.claude/projects`，报告写入 `~/.local/state/agent-desk/logs/memory-check`。
`hook post-write` 供 Claude Code 的 PostToolUse 调用，例如：

```json
{"hooks":{"PostToolUse":[{"matcher":"Write|Edit|MultiEdit","hooks":[{"type":"command","command":"/path/to/agent-desk/bin/desk hook post-write"}]}]}}
```

## MCP 服务

将 `bin` 加入 PATH 后，在 Codex 中注册：

```sh
codex mcp add desk -- desk mcp
```

Claude Code 可在项目的 `.mcp.json` 中配置（也可将 `desk` 换成
`/path/to/agent-desk/bin/desk`）：

```json
{"mcpServers": {"desk": {"command": "desk", "args": ["mcp"]}}}
```

服务使用标准输入输出通信，继承 `DESK_HOME`。支持表单的客户端可通过
`desk_review` 直接向用户询问；其他客户端应使用提问工具，取得用户原话后调用
`desk_answer`。解除 hold 仍须用户在自己的终端操作。

## 插件安装

插件支持 Claude Code 和 Codex。先确保 `desk` 可执行文件位于
`~/.local/bin/desk`，或设置 `DESK_BIN` 为其绝对路径。预览安装步骤：

```sh
python3 tools/install_plugin.py
```

确认后使用 `python3 tools/install_plugin.py --apply` 安装；可加 `--claude`
或 `--codex` 只安装对应平台。`CLAUDE_BIN` 和 `CODEX_BIN` 可覆盖客户端命令。
Codex 的用户级 hook 会合并到 `~/.codex/hooks.json`，已有文件会先备份；
需要在 Codex 交互界面里信任 hook 一次。Claude 的用户级 hook 配置不变。
安装后可说“看一下 desk”，Claude Code 也可用 `/desk`。解除 hold 仍需在自己的终端操作。

## /desk 斜杠命令（Claude Code）

安装上述插件后，在 Claude Code 终端输入 `/desk`，逐个选择推荐答案或输入原话；
也可用 `/desk 项目名` 只回答指定项目。回答立即记录，本轮结束后交给当前会话处理。
安装步骤包含 Claude 的 `desk-ui` 插件；先预览 `python3 tools/install_plugin.py`，
再用 `python3 tools/install_plugin.py --apply --claude` 安装。
Codex 插件不能挂接直接运行程序的斜杠命令，可说“看一下 desk”交给模型处理。

## 巡查与通知

`desk watch` 对账后台任务并通知任务丢失、长时间没有输出或认领后没有动静。
还会提醒已回答但一直没人接手的工单。默认分别等待 20、30 和 30 分钟，
可用 `--stall-min`、`--idle-min`、`--answer-min` 调整；首次巡查建立基准，
只提醒基准时间起的回答。状态和简报使用默认的 30 分钟阈值；
`desk run --stall-min N` 可为单个任务设置超时。`desk status --json` 输出状态。
通知使用 `DESK_NOTIFY_SEND` 指定的程序，失败会记入工单事件。
资源排队超过 30 分钟时也会通知一次，可用 `desk watch --queue-min N` 调整。
`desk status` 显示占用者、占用分钟数；JSON 的 `queued` 包含排队起点 `since` 和
占用者列表 `held_by`。同一任务每次排队只提醒一次。

运行 `python3 tools/install_watch.py` 预览用户级定时器，使用 `--apply` 安装并启用；
定时器每五分钟巡查一次。`DESK_BIN` 可指定 desk 的绝对路径。

## 资源锁

使用 `desk run 工单 --lock container -- 命令` 排队占用资源；可重复指定 `--lock`，
不带 `:N` 时使用 `<desk home>/locks/capacity.json` 中该名字的全局名额，
例如 `{"sim": 4}` 让所有 `--lock sim` 和 `desk lock sim` 最多同时运行 4 个。
`desk home` 是 `DESK_HOME`（默认 `~/agent-desk/state`）。
文件或名字不存在时名额为 1；文件必须是 JSON 对象，名字对应的值必须是正整数，
损坏或非法时返回 2，并提示文件路径及期望格式。
兼容 `--lock gpu:2`、`desk lock gpu:2`，显式 `:N` 优先于全局配置；
统一控制名额时应省略 `:N`。

```sh
desk capacity sim 4       # 设置仿真全局最多同时 4 个
desk capacity            # 列出已配置或已使用的锁：名额及当前占用数
desk capacity sim --reset # 删除 sim 的配置，恢复默认 1 个
```

设置和重置通过同目录临时文件加 rename 原子写入。每轮抢锁前重新读取配置，
因此修改名额后，排队任务在下一次轮询就会采用新名额；缩小名额不会终止已有任务。
多名额资源全部占满才显示排队；`desk status` 显示名额和最多 4 个占用者，
更多时显示总数，`desk status --json` 的 `held_by` 保留完整占用者列表。
整任务锁从命令开始前一直持有到命令结束。成功任务默认不通知，需要通知时加 `--notify`。

多步脚本用 `desk lock <名>[:N] -- <命令…>` 只在真正执行重活时持锁；任务本身的
`desk run` 不带锁。例如 `steps.sh` 里每个仿真步写成：

```sh
desk lock sim -- bash run_one.sh case_a
desk lock sim -- bash run_one.sh case_b
# 提交整个脚本：desk run T-0001 -- bash steps.sh
```

`desk lock` 与 `desk run --lock` 共用槽位，阻塞等锁时向 stderr 输出一次“等待资源 名”，
命令结束即释放，退出码透传，无法启动返回 127。任务子进程会收到 `DESK_JOB_ID`；
单步等待会显示为任务排队，并记录等待、取得和释放事件。任务已持同名锁时直接运行，
已持其他锁时拒绝并返回 2；需要同时占用多个资源时把所有锁写到 `desk run --lock` 上。
任务外也可直接使用 `desk lock`，状态中会显示占用进程号。
`DESK_LOCK_POLL_S` 控制两种锁的轮询秒数，默认 5，须为有限正数。

### 锁名约定

| 锁名 | 使用范围 |
|---|---|
| `container` | 只给 `example-sim` 容器里的编译和测试 |
| `sim` | 一切吃 CPU 的仿真：Gazebo、仿真容器、多进程快仿、bench |
| `gpu` | GPU 训练、推理和计时 |
| `rosbag` | 录包回放和使用 ROS 网络的联调 |

脚本不要自己看系统负载等待，用锁排队；不要在持锁时等别的任务。

## 夜间自动档

`desk autopilot on [--until 08:00] [--project 项目名]... [--max-continues 50]`
开启自动档；结束时间可用本地 HH:MM 或 ISO 时间，省略时为次日 08:00。
不指定项目时覆盖全部项目。`desk autopilot status --json` 查看状态，
`desk autopilot off` 关闭并生成夜间报告。`desk watch` 会在到期后生成报告。
`desk autos --json` 查看待确认的自动决定，`desk confirm-auto <qid>` 确认，
`desk reanswer <qid> <新回答>` 改答并重新处理工单。

`desk ask` 可重复指定 `--stop car|push|delete|rules|holdout|sandbox` 标记硬停点。
问题、推荐或选项中出现以下词也会停下等用户（不区分大小写）：上车、动车、车上、实车、
推送、push、合并请求、merge request、发布、删除、覆盖、清空、CLAUDE.md、EXECUTOR、
判定规则、holdout、留出集、沙箱、danger-full-access、联网。

在 Claude Code 的 `~/.claude/settings.json` 的 `hooks.Stop` 添加以下项；Codex 在
`~/.codex/hooks.json` 的 `hooks.Stop` 添加同样的项，路径换成实际 `desk` 路径：

```json
{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"/path/to/agent-desk/bin/desk hook stop"}]}]}}
```

## Codex 自动分派

主代理可以自行判级并调用 `desk dispatch 工单号 --task '独立任务' --test '验收命令'`。未分级时自动调用只读 Astra 判级，随后启动本地 Codex 工作进程。验收失败自动升档，成功后交回主代理复核。需要已登录的 Codex CLI，会使用模型额度。普通建单、查询和独立验收不启动模型。详见[分派、风险和停止条件](docs/MODEL_GUIDANCE.md)。

## 会话内子代理

`bin/desk-activity` 记录主会话和子代理的工具调用，供巡查及自动档判断活动。
在 Claude Code 的 `~/.claude/settings.json` 中将下列配置合并到 `hooks`，
路径换成本仓库的绝对路径。`PreToolUse` 不设置 matcher，才能记录所有工具调用：

```json
{"hooks":{"PreToolUse":[{"hooks":[{"type":"command","command":"/path/to/agent-desk/bin/desk-activity"}]}],"SubagentStop":[{"hooks":[{"type":"command","command":"/path/to/agent-desk/bin/desk-activity"}]}]}}
```

Codex 的 `PreToolUse` 可使用 `Bash` matcher 配置同一命令；Codex 是否提供
相同的子代理字段尚未核实。`desk watch --subagent-stall-min 20` 可调整子代理
空闲提醒阈值；`desk status` 和 `desk status --json` 显示会话内子代理。

用 `desk gpu` 查看显存，`desk run` 和 `desk accept` 支持可选的单卡显存门槛。用 `desk learn` 把经验关联到已通过的验收项，`desk lessons --query 关键词` 查询。用法与统计口径见 [工单验收说明](docs/ACCEPTANCE.md)。

[技能治理与工作空间](docs/ROUTING.md)介绍 `desk route` 按目录选取候选入口、`desk govern` 检查本机索引，以及会话启动和定时巡查的职责。

[SSH 工作空间](docs/REMOTE.md)介绍通过同一会话检索远端技能、托管后台任务及断线后按原键接续。
