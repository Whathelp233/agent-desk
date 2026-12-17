# 在 macOS 和 Linux 上使用 Desk

## 安装

需要 Git 和 Python 3.12 或更新版本。安装器写入当前用户的启动脚本，记录 Python 和仓库的绝对路径。请保留仓库目录及该解释器。安装器不会修改 shell 配置或客户端权限。

在仓库根目录运行以下命令。第一条只预览，第二条安装，最后两条在终端中检查入口。

```sh
python3 tools/install.py
python3 tools/install.py --apply
export PATH="$HOME/.local/bin:$PATH"
desk --help
```

已有不同的 desk 文件或符号链接时，安装器会保留它。可通过 --bin-dir 另选空目录，并在安装插件和巡查时显式设置 DESK_BIN。卸载时先停用巡查和自己配置的客户端钩子，再移除安装器生成的启动脚本。原有工单不会被清除。

## 验证

```sh
python3 -m unittest discover -s tests -v
python3 tools/platform_smoke.py
python3 tools/platform_smoke.py --jobs
```

前两条使用临时目录。第三条会在当前用户会话中提交一个真实的一次性任务，验证安装、路由、嵌套验收、交接及关单，不安装定时器。macOS 需要已登录的图形会话和可用的 gui/UID 域，Linux 需要用户级 systemd。macOS 可追加 --timer，用唯一标识的临时 LaunchAgent 触发首次巡查，验证报告、重复安装和卸载。CI 在 macOS 图形域可用时启用真实任务和临时巡查，否则仅运行临时目录测试。测试不会确认系统通知横幅是否可见。

## 客户端与技能

按 [README](../README.md) 安装所需客户端插件，把 [共享流程](SHARED_WORKFLOW.md) 作为两个客户端的规则入口。当前设备的两个会话需使用同一个数据目录和不同的会话标识。先按 [路由说明](ROUTING.md) 调整示例目录，再启用索引。两台机器之间不会自动同步工单、资源锁或技能，不要将工作中的 SQLite 数据库放进同步盘。

## 后台执行与巡查

```sh
python3 tools/install_watch.py
python3 tools/install_watch.py --apply
desk status --json
```

新安装也可用 `python3 tools/install.py --watch --apply` 安装入口和巡查。卸载定时器时执行 `python3 tools/install_watch.py --uninstall --apply`。

| 功能 | macOS | Linux |
| --- | --- | --- |
| 后台任务 | 当前用户的 launchd 一次性任务 | 用户级 systemd-run |
| 巡查 | 每 300 秒触发的 LaunchAgent | 每 5 分钟触发的 systemd timer |
| 通知 | osascript，需系统允许通知 | notify-send，需桌面通知服务 |
| 内存限制 | 显式指定 --mem 会拒绝启动 | 默认 3G，可通过 --mem 调整 |
| 资源查询 | 无 nvidia-smi 时显示系统内存 | 使用 nvidia-smi 查询 NVIDIA 显存 |

macOS 可用 `launchctl print "gui/$(id -u)/local.agent-desk.watch"` 查看巡查服务。后台任务使用临时配置，不在登录时重放。注销或重启可能中断任务。状态不明确时先检查 desk show、desk jobs 和日志目录中的 launcher.log、out.log，确认外部操作的结果后再重试。后台服务不会继承全部终端环境。需要特定环境时使用明确的可执行路径或项目启动脚本。命令行会进入日志，避免传递密钥。

在 Apple Silicon 上，`desk gpu --json` 提供 type 为 system_memory 的对象，包含 total_mib、system_free_percent 和 dedicated_vram=false。比例来自 memory_pressure 的系统级估计，不能用来推算某个进程能分配的 GPU 内存。没有 nvidia-smi 时会拒绝 --gpu-free-mib。需要限制并发时用 `desk run 工单号 --lock gpu -- 命令`，该锁只协调 Desk 任务。
