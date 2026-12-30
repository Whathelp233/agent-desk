# Agent Desk

**让 Codex 和 Claude Code 共用一份本地工单，换会话后也能接着做。**

[![Platform checks](https://github.com/Whathelp233/agent-desk/actions/workflows/platform.yml/badge.svg?branch=main)](https://github.com/Whathelp233/agent-desk/actions/workflows/platform.yml)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB)
![macOS and Linux](https://img.shields.io/badge/macOS%20%7C%20Linux-24292f)

[快速体验](#快速体验) · [安装](#安装) · [自动分派](#自动分派) · [文档](#文档) · [开发与验证](#开发与验证)

一个会话修复脚本，另一个会话接手跑测试。双方都能看到谁在处理、哪些依赖还没完成、上一次验收为什么失败。工单和验收记录保存在本机，基础流程只需 Git 和 Python 标准库。

```text
$ desk plan T-0001
T-0001 idle 更新统计工具 等 T-0002
  T-0002 可接手 修复重复计数 unit=missing
    模型建议 D2 → D2（无附加风险，同项失败 0 次） gpt-6-luna medium · 自动验收
```

## 快速体验

在临时数据目录创建一张工单，跑一组真实的单元测试，再查看验收记录。这个例子不需要模型账号，也不会改动日常工单。

```sh
git clone https://github.com/Whathelp233/agent-desk.git
cd agent-desk
```

```sh
(
  set -eu
  export DESK_HOME="$(mktemp -d)"
  echo "演示数据目录 $DESK_HOME"
  id=$(bin/desk add '验证工单状态计算' --check unit)
  bin/desk claim "$id"
  bin/desk accept "$id" --name unit --test 'python3 -m unittest discover -s tests -p test_model.py'
  bin/desk checks "$id"
  bin/desk done "$id" --note '状态计算测试通过'
  bin/desk history --limit 1
)
```

`checks` 会列出测试结果、耗时和报告位置。验收失败时，示例会在关单前停止。想试试两个会话交接，参见[共享工作流程](docs/SHARED_WORKFLOW.md)。

## 安装

需要 Git、Python 3.12 或更高版本，以及 macOS 或 Linux。在仓库根目录运行以下命令，先预览，再安装用户级入口。

```sh
python3 tools/install.py
python3 tools/install.py --apply
export PATH="$HOME/.local/bin:$PATH"
desk --help
```

安装器会记录当前仓库和 Python 的绝对路径。请保留原目录。接入 Codex 或 Claude Code 时，可选择[插件安装](docs/CLI.md#插件安装)或 [MCP 配置](docs/CLI.md#mcp-服务)。

## 自动分派

主代理根据任务范围和风险选择执行模型。没有预先分级时，`desk dispatch` 调用只读 Astra 判级。本地任务默认[精简子代理上下文](docs/CONTEXT.md)，需要外部工具时由主代理选择完整模式。工作进程完成后，Desk 运行主代理指定的测试。

| 任务示例 | 默认起点 | 验收失败后 |
| --- | --- | --- |
| 日志统计、可独立测试的数据清洗 | Luna Medium | Sol Medium |
| 跨模块开发、性能优化 | Sol Medium | Astra Medium |
| 核心模型改动、昂贵训练 | Astra Medium | Astra High |
| 需要最高档复核的任务 | Astra High | 暂停，交还主代理 |

`desk dispatch` 需要已登录的 Codex CLI，会消耗模型额度并修改当前目录。测试通过后，主代理仍需检查改动再关单。详见[分派示例、风险分级与停止条件](docs/MODEL_GUIDANCE.md)。

## 文档

| 我想做什么 | 从这里开始 |
| --- | --- |
| 配置 macOS 或 Linux 后台任务与通知 | [平台指南](docs/PLATFORMS.md) |
| 在 Codex 和 Claude Code 之间交接 | [共享流程](docs/SHARED_WORKFLOW.md) |
| 拆任务、设置前置依赖、检查验收报告 | [工单与验收](docs/ACCEPTANCE.md) |
| 限制并发，避免两个任务争用同一资源 | [资源锁](docs/CLI.md#资源锁) |
| 在另一台机器上运行任务，断线后继续查看 | [SSH 工作空间](docs/REMOTE.md) |
| 按项目检索技能和参考资料 | [技能路由](docs/ROUTING.md) |
| 查看命令、插件、钩子和巡查配置 | [命令与客户端配置](docs/CLI.md) |

## 数据与权限

默认启动时不会向模型注入工单、其他项目状态或技能路由提示。用 `desk brief` 主动查看完整简报，或选择[只显示当前项目待办数](docs/CONTEXT.md)。

默认数据目录为 `~/agent-desk/state`，可用 `DESK_HOME` 更改。两个客户端要共享工单，请指向同一份本地数据，并使用各自的会话标识。跨机器协作请使用 SSH，避免通过同步盘同时写入 SQLite 数据库。

工单、命令输出和验收日志可能包含项目私有信息。提交问题时，请先移除凭据、个人路径、主机信息和业务数据。模型调用会把任务内容交给已配置的提供方。

## 开发与验证

```sh
python3 -m unittest discover -s tests -v
python3 tools/platform_smoke.py
```

提交改动时，请附上复现步骤、运行平台和相关测试结果。涉及后台服务的改动请参阅[平台验证指南](docs/PLATFORMS.md#验证)。
