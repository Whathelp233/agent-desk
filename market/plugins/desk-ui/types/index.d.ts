export type DeskTicket = {
  ticket: string
  title: string
  name?: string
  minutes?: number
  exit_code?: number | null
}

// `desk status --json` 的输出
export type DeskStatus = {
  running: DeskTicket[]
  failed: DeskTicket[]
  stalled: DeskTicket[]
  idle: DeskTicket[]
  // 旧版 desk 没有下面两个字段：缺失时视为 []
  queued?: DeskTicket[]
  unclaimed?: DeskTicket[]
  // 夜间自动档。旧版 desk 没有该字段；缺失或格式不对时视为关闭。
  autopilot?: { on: boolean, until?: string, projects?: string[] }
  // 会话内子代理。旧版 desk 没有该字段；缺失时视为 []，存在但不是数组则整次结果无效。
  subagents?: DeskSubagent[]
}

// `desk status --json` 的 subagents 中的一项
export type DeskSubagent = {
  session: string
  agent_id: string
  agent_type: string
  idle_minutes: number
  stalled: boolean
}

// `desk autos --json` 的一项：夜里自动做的、还没确认的决定
export type DeskAuto = {
  qid: number
  ticket: string
  title: string
  question: string
  answer: string
  options: string[]
  rec: string
  answered_at: string
}

declare module 'claude-code' {
  interface PluginState {
    'desk-ui': { status: DeskStatus | null }
  }
}
