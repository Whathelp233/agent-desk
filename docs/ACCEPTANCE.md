# 在 Desk 里拆分和验收工单

先确定交付条件，再拆出可以独立完成的部分。Codex 在会话里分派工作，Desk 记录依赖、资源占用和证据。下游解锁后可由主助手认领，仅显式调用 [desk dispatch](MODEL_GUIDANCE.md) 启动 Codex 工作进程。普通工单不会自行运行。验收优先使用 DESK_ACCEPT_BIN 或 PATH 中的 codex-accept，未安装时使用仓库内置版本。外部版本需支持 --report-dir 和 --ticket。

## 从两路测试到集成验收

以下示例在 Desk 仓库根目录运行，使用临时工单库。两条分支各自独立。实际项目可在不同工作目录按相同编号并行执行。

```bash
(
  set -eu
  export DESK_HOME="$(mktemp -d)"
  echo "$DESK_HOME"
  root=$(bin/desk add '验证工单流程' --check integration)
  state=$(bin/desk add '状态计算' --parent "$root" --check unit)
  history=$(bin/desk add '历史记录' --parent "$root" --check unit)
  review=$(bin/desk add '复核接口' --parent "$root" --needs "$state" --needs "$history")
  bin/desk plan "$root"
  bin/desk accept "$state" --name unit --test 'python3 -m unittest discover -s tests -p test_model.py'
  bin/desk done "$state"
  bin/desk accept "$history" --name unit --test 'python3 -m unittest discover -s tests -p test_history.py'
  bin/desk done "$history"
  bin/desk plan "$root" --json
  bin/desk accept "$review" --test 'python3 -m unittest discover -s tests -p test_mcp.py'
  bin/desk done "$review"
  bin/desk accept "$root" --name integration --lock cpu --test 'python3 -m unittest discover -s tests -p test_workflow.py'
  bin/desk checks
  bin/desk report "$root" ready
  bin/desk show "$root"
)
```

## 调度与关闭条件

- 创建工单时，--parent 归入一个未结束的父工单。--needs 可重复，要求前置工单均为 done。没满足时不能 claim、run、accept、report ready 或 done。循环关系整单回滚。旧 --after 仍为等结束的阶段提示。
- 父工单可以在子工单运行期间协调工作。所有直接子工单结束后才能执行父工单验收、提交复核或关闭。明确放弃并写原因的子工单从范围中移除，但不会解锁依赖它的 --needs。若计划取消，先处理下游，再放弃父工单。追加子工单后必须重跑父工单的验收。
- --check 可重复，预先指定必须执行的检查。每次 desk accept 也会登记一个必测项，默认名 default。每个名称以最近一次为准，使用相同名称重试。为单元、离线和真机验收使用不同的名称。无必测项且从未运行过验收的旧工单保持原有行为。
- desk plan 展示所有层级的子工单、等待项和检查状态。可接手仅表示当前没有阻塞条件，仍需按项目要求判断权限和硬件条件。MCP 的 desk_add 支持 parent 字符串、needs 和 check 字符串数组。执行命令仅通过 CLI。
- 对参与工作流的工单，后台工作未结束时不能提交复核或关单。后续 desk run 会使旧验收失效。用同一 Desk 直接执行 `desk run 工单 --lock sim -- desk accept 工单 --name offline --test '…'` 时仅替换同名验收，多个并发检查建议直接使用前台 desk accept。
- 测试成功不会自动关单。主助手仍须审查本次改动、实际用例、跳过项和需求，必要时在最终版本上重测，再提交 ready 或 done。报告对应一次执行，不会探测后续源码变化。

## 验收命令与报告

在当前目录运行，可重复传 --build、--test、--pending、--lock。命令使用引号拆分，不隐式运行 shell。只传可信、可中断、不会触碰未授权设备的命令。报告包含本地命令行和日志，不要把密钥放入命令。

```bash
desk accept T-0123 --name offline --lock sim --timeout 600 --test 'python3 offline_tests.py'
desk checks T-0123 --json
desk checks --project sample
```

- 资源锁复用 desk capacity 配置，只接受锁名，按名称排序获取。不同工单或不同验收项可以并行，同一工单的同名验收不能重复启动。等待资源时不占 SQLite 写锁。超时只针对每条命令，不含等待锁。后台运行时由外层 desk run --lock 获取全部资源，避免重复持锁。
- 返回 0 表示命令全部通过，1 表示失败，2 表示参数或工具错误，3 表示部分验收或工单条件未满足。未通过时先查看输出和报告，解决缺项后重跑同名检查。中途被强制杀死时，确认进程退出后重跑同名检查，会将遗留记录标为 interrupted。
- 每次报告在 DESK_HOME 下独立的 acceptance 目录中保存。desk show 显示最新结果，desk checks 包含历史尝试。报告缺失、错单、状态与退出码不匹配或成功报告缺少指定测试，均不能通过。
- 首次通过率按工单编号和验收项名称分组，取每组第一次结束的尝试。累计执行时间为各验收进程耗时之和，排队时间只覆盖 desk accept 自身等待资源的时间。外层 desk run 的排队、模型工时和 Token 不计入。

## 复现实测

在本仓库运行 `python3 tools/bench_accept.py --rounds 3`。该命令在临时库里用相同四组离线测试交替运行 1、2、4 路验收，核对各组成功和用例数后，以各轮中位耗时计算加速比。计时范围从提交验收至所有验收进程结束，包括工具启动开销。结果只反映此机器、此批测试的吞吐量，不推断多模型开发速度。

## 统计尝试与并发

`desk checks 工单号 --json` 在 summary 里补充了两组数据。spans 用已结束记录的结束时间和执行耗时重建半开区间，busy_seconds 为去掉重复计算的执行秒数，peak 为峰值并发数。缺少时长、时间戳无时区或时长非正的记录计入 ignored。它不包含两次执行之间的空闲或排队时间。系统时钟跳变可能影响区间估算。

by_name 按验收项列出首次通过、重试后通过、回归和仍未通过的工单数。回归指此前通过、最后一次未通过，已计入未通过的总数。没有结束的尝试不参与分组，查看实时情况用 `desk status`。

## 单卡显存检查

```bash
desk gpu --json
desk accept T-0123 --name inference --gpu-free-mib 2048 --gpu-wait 120 --test 'python3 evaluate.py'
desk run T-0123 --gpu-free-mib 4096 --gpu-wait 300 -- python3 train.py
```

这两条执行命令中的数字只是示例。按实际工作负载估算峰值和余量。指定 --gpu-free-mib 时自动申请全局 gpu 锁，无需重复加锁。取得资源锁后读取 nvidia-smi，达到门槛才启动命令。--gpu-wait 从拿到锁后开始计时，默认只查一次，另计探测命令自身的超时。总量不够、显存读数异常或出现多卡时直接报错。已有后台任务请把显存要求放在外层 desk run 上，内层 desk accept 不再申请锁。单卡建议保留全局 gpu 名额为 1。

显存检查只在启动前执行，无法预留显存或控制 Desk 之外的程序。未指定门槛的命令保持原行为。不要把训练脚本设为验收命令，长训练使用 desk run。

## 记录与复用经验

```bash
desk learn T-0123 --name offline --when '回放结果包含多个判据' --action '同时验证整体通过字段和关键数值，复核失败原因'
desk lessons --project sample
desk lessons --query 回放 --json
```

在人工或主助手复核后，使用已有的成功验收项登记适用条件和做法。每个工单的同名验收项只展示最新一条建议。检索时校验最新验收状态、报告路径和登记时的 SHA-256 摘要。报告被删改、对应验收项过期或重跑、工单被放弃时默认隐藏，用 --all 可查看失效标记。再次验证后需重新登记。记录只能证明有关联的验收结果，复用前仍需核对当前项目条件。经验文本不会作为指令执行，也不会自动改写全局规则。
