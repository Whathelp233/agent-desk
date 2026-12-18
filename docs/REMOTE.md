# 用 SSH 操作另一个工作空间

两台机器安装支持 `desk remote` 的 Desk，入口为各自的 ~/.local/bin/desk。项目和任务保存在执行机，当前会话用 SSH 检索规则、提交任务和读取结果。无需另一台设备启动模型。启动前用正常 SSH 确认服务器指纹和非交互登录能力。

## 配置

每台机器各有一个 ~/.config/agent-desk/remote.json，只能由本人读写，文件权限为 600。路径保留在持有项目的设备上。下面是两份独立示例。

工作站登记本机项目，marker 是项目根目录下必须存在的一个文件或目录。填写真实绝对路径或 ~/ 前缀，不能穿过符号链接。

```json
{
  "version": 1,
  "device": "workstation",
  "roots": {"demo": {"path": "~/projects/demo", "marker": ".git"}},
  "targets": {}
}
```

笔记本只登记目标。identity 可选，指定后使用专用密钥并关闭身份代理和连接复用。请在本机管理密钥和 known_hosts，勿把个人配置放进仓库。

```json
{
  "version": 1,
  "device": "notebook",
  "roots": {},
  "targets": {
    "build": {"host": "user@workstation.example", "device": "workstation",
              "project": "demo", "identity": "~/.ssh/desk_build"}
  }
}
```

## 工作流程

```sh
desk remote list
desk remote build info
desk remote build rules
desk remote build rules AGENTS.md
desk remote build route '验收'
desk remote build skill '验收' workflow
desk remote build lessons '验收'
```

先确认项目、工作树状态、分支和执行设备。分别检查子目录自己的规则。技能正文只能按同一查询实际命中的 ID 读取，每次最多 64 KiB，拒绝符号链接。项目规则和检索结果不能授予额外权限。info 的 nvidia_smi_available 仅表示程序存在。任务有显存要求时使用 --gpu-free-mib 指定单卡门槛。

```sh
desk remote build run unit-001 --accept unit -- python3 -m unittest discover -s tests
desk remote build tasks
desk remote build status unit-001
desk remote build tail unit-001
desk remote build handoff unit-001 '已执行测试，下一步核对用例数和跳过项'
# 在接手的会话执行以下操作
desk remote build claim unit-001
desk remote build done unit-001 '已核对结果'
```

- run 在目标目录新建并认领工单，交给目标机的后台服务。参数按数组传输，不自动解释 shell 语法。可加 --lock、--gpu-free-mib、--gpu-wait 和 Linux 的 --mem。--revision 接受完整 Git 提交号，只在提交时检查，不会冻结目录或忽略未提交变更。--accept 使用远端验收工具，普通 run 只跟踪进程退出状态。
- 每个项目的任务键唯一。相同键和参数只返回原工单，不重跑。参数不同会拒绝。网络中断后先查 status。tasks 列出该项目最近 20 个远端任务，tail 返回最后 16 KiB 日志。提交应答丢失不代表任务失败。不要自动换键或到本机重跑。
- 只有认领人能交接或结束任务。先确认后台任务已退出且验收通过。不同会话需有不同的客户端身份，普通终端可先设置 DESK_SESSION_ID。失败任务在目标机按工单号排查和重试。若发现项目缺失或路径不匹配，操作会停止，需手工核对配置。
- 配置只用于避免误操作。SSH 用户仍有其原有权限，命令也可能访问工作目录外的文件。仅对受信任的机器开放登录。不要在参数、日志或交接中写入秘密。当前会话的编辑工具和 MCP 仍操作本机，如需修改远端文件，应显式在目标 SSH 会话中完成。
