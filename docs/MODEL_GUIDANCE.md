# 为 Codex 工单选择执行模型

主代理读完任务后判断基础难度，给每个独立子工单单独分级。Desk 根据风险和实际验收记录计算建议。它不会调用模型、启动子代理、修改客户端配置或绕过认领和依赖。客户端不支持指定模型时，保留主代理验收和风险控制。

| 难度 | 适用任务 | 默认模型与推理强度 |
| --- | --- | --- |
| D1 | 查询日志、汇总统计 | GPT-6 Luna Medium |
| D2 | 有自动验收的独立工具、数据清洗 | GPT-6 Luna Medium |
| D3 | 跨模块开发、性能优化、复杂约束 | GPT-6.2 Sol Medium |
| D4 | 分布式训练或核心设计 | GPT-6.3 Astra Medium |
| D5 | 研究路线、实验归因 | GPT-6.3 Astra High |

## 使用

```sh
id=$(desk add '多卡调度器' --level D2 --risk multi-host --check schedule)
desk model "$id" --json
desk plan "$id"
```

上例按 D3 推荐 Sol。已有工单用 `desk model "$id" --level D3 --risk gpu-cost` 整体替换分级和风险。只指定等级会清空风险。用 `desk model "$id" --clear` 撤销分级。变更需遵守原工单归属，已结束工单只读。未分级的工单保持原有展示，单查模型的 JSON 输出为 null。MCP 的 desk_add 支持 level 和 risk 数组，desk_show 返回建议。

有风险时提高一档，最高 D5。重复或同时命中多个风险只升一次，再取所有风险下限的最高值。

- 至少 D3，跨仓库 cross-repo、跨机器 multi-host、需求不清 unclear、缺少自动验收 no-tests。
- 至少 D4，昂贵训练 gpu-cost、核心模型改动 core、不可逆操作 irreversible。

任务可能造成不可逆后果时仍应独立确认授权。先明确验收标准，遇到无法自动检查的结果，主代理应独立复核。

## 返工规则

同一工单、同名验收自最近一次 pass 后的 fail 次数决定升级。多个验收项取最大值，避免把无关失败相加。未完成、partial、error 和 interrupted 不计数。重新分级不删除历史。若测试命令写错导致 fail，修正后沿用原名重测。通过后该项计数清零。

Luna 首次失败允许原档返工，第二次失败建议 Sol，随后依次为 Astra Medium、Astra High。Sol 及以上每次失败升一级，最高档仍失败则提示暂停，重新评估方案。若已发现架构错误，直接重新分级。建议不会自动重试，也不改变验收状态。

## 依据与局限

分级参考同一 GPU 调度开发任务的三档实测。三种 Medium 模型均通过基础和中等测试。高难度返工后在六个新变体中 Sol 通过六个、Luna 五个、Terra 四个。每档仅生成一次，故纯编码默认路径暂不纳入 Terra。D4 和 D5 是保守的风险策略，未对 Astra 做同题验证。模型建议不预测套餐剩余额度。
