import { atom, read, update } from 'claude-code'
import type { EngineInterface, On, ProcessRunResult, Timer } from 'claude-code'

import type { DeskStatus, DeskSubagent, DeskTicket } from '../types'
import { deskArgv } from './desk'

const status = atom({ plugin: 'desk-ui', key: 'status' } as const, null)

const REFRESH_MS = 30_000
const TITLE_MAX = 16
const FIELDS = ['running', 'failed', 'stalled', 'idle'] as const
const OPTIONAL_FIELDS = ['queued', 'unclaimed'] as const
const PROBLEM_WORDS = {
  failed: '后台任务失败',
  stalled: '卡住了',
  idle: '没人做',
  unclaimed: '已答没人接手',
} as const

type StatusKey = (typeof FIELDS)[number] | (typeof OPTIONAL_FIELDS)[number]
type ProblemKind = keyof typeof PROBLEM_WORDS
type Problem = { kind: ProblemKind, ticket: DeskTicket }
type Part = { text: string, color?: 'error' | 'warning' | 'suggestion', dim?: boolean }

let timer: Timer | undefined

function clip(title: string): string {
  const chars = [...title]
  return chars.length > TITLE_MAX ? `${chars.slice(0, TITLE_MAX).join('')}…` : title
}

// 可选字段缺失（旧版 desk）时视为 []；存在但不是数组则整次结果无效。
function tickets(s: DeskStatus, key: StatusKey): DeskTicket[] {
  return s[key] ?? []
}

// 可选字段缺失（旧版 desk）时视为 []。
function subagents(s: DeskStatus): DeskSubagent[] {
  return s.subagents ?? []
}

function stalledSubagents(s: DeskStatus): DeskSubagent[] {
  return subagents(s).filter(agent => agent.stalled === true)
}

function parseStatus(stdout: string): DeskStatus {
  const data = JSON.parse(stdout) as Record<string, unknown> | null
  if (data === null || typeof data !== 'object' || !FIELDS.every(key => Array.isArray(data[key]))) {
    throw new Error('字段缺失或不是数组')
  }
  for (const key of OPTIONAL_FIELDS) {
    if (data[key] !== undefined && !Array.isArray(data[key])) {
      throw new Error(`${key} 不是数组`)
    }
  }
  const agents = data.subagents
  if (agents !== undefined) {
    if (!Array.isArray(agents)) throw new Error('subagents 不是数组')
    if (!agents.every(agent => typeof agent === 'object' && agent !== null)) {
      throw new Error('subagents 里有不是对象的项')
    }
  }
  return data as DeskStatus
}

function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

// 自动档开着时返回 `自动档到 HH:MM`（本地时间）；关着、字段缺失或 until 不是合法时间都返回 null。
function autopilotLabel(s: DeskStatus): string | null {
  const ap: unknown = s.autopilot
  if (typeof ap !== 'object' || ap === null) return null
  const { on, until } = ap as { on?: unknown, until?: unknown }
  if (on !== true || typeof until !== 'string') return null
  const end = new Date(until)
  if (Number.isNaN(end.getTime())) return null
  return `自动档到 ${pad2(end.getHours())}:${pad2(end.getMinutes())}`
}

function problems(s: DeskStatus): Problem[] {
  return (['failed', 'stalled', 'idle', 'unclaimed'] as const).flatMap(kind =>
    tickets(s, kind).map(ticket => ({ kind, ticket })))
}

function parts(s: DeskStatus): Part[] {
  const out: Part[] = []
  const auto = autopilotLabel(s)
  if (auto) out.push({ text: auto, color: 'suggestion' })
  const row = (label: string, list: DeskTicket[], color: 'error' | 'warning') => {
    const [first] = list
    if (first) out.push({ text: `${label} ${list.length}：${clip(first.title)}`, color })
  }
  row('失败', tickets(s, 'failed'), 'error')
  row('卡住', tickets(s, 'stalled'), 'warning')
  row('没人做', tickets(s, 'idle'), 'warning')
  row('没人接手', tickets(s, 'unclaimed'), 'warning')
  const stalled = stalledSubagents(s).length
  if (stalled) out.push({ text: `子代理卡住 ${stalled}`, color: 'warning' })
  if (s.running.length) out.push({ text: `执行中 ${s.running.length}`, dim: true })
  const agents = subagents(s).length
  if (agents) out.push({ text: `子代理 ${agents}`, dim: true })
  const queued = tickets(s, 'queued').length
  if (queued) out.push({ text: `排队 ${queued}`, dim: true })
  return out
}

// 读取失败时保留上一次结果，只记 debug 日志，不打扰用户。
// 首次刷新（会话开始）只记下结果，不弹 toast。
async function refresh($: EngineInterface, isFirst: boolean): Promise<void> {
  const cwd = await $.session.cwd()
  let result: ProcessRunResult
  try {
    result = await $.process.run(deskArgv(['status', '--json']), { cwd })
  } catch (error) {
    $.ui.log(`desk 状态读取失败：${String(error)}`, { to: 'debug' })
    return
  }
  if (result.exitCode !== 0) {
    $.ui.log(`desk 状态读取失败：退出码 ${result.exitCode} ${result.stderr.trim()}`,
      { to: 'debug' })
    return
  }
  let fresh: DeskStatus
  try {
    fresh = parseStatus(result.stdout)
  } catch (error) {
    $.ui.log(`desk 状态 JSON 无效：${String(error)}`, { to: 'debug' })
    return
  }

  const previous = await read($, status)
  await update($, status, () => fresh)
  if (isFirst || previous === null) return

  const seen = new Set(problems(previous).map(p => `${p.kind}:${p.ticket.ticket}`))
  const added = problems(fresh).filter(p => !seen.has(`${p.kind}:${p.ticket.ticket}`))
  const [first] = added
  if (first) {
    const more = added.length > 1 ? `，另 ${added.length - 1} 件` : ''
    $.ui.toast(`desk：${first.ticket.title} ${PROBLEM_WORDS[first.kind]}${more}`)
  }

  // 子代理按 agent_id 比较：上一次没有卡住、这一次卡住的才算新出现。
  const seenAgents = new Set(stalledSubagents(previous).map(agent => agent.agent_id))
  const addedAgents = stalledSubagents(fresh).filter(agent => !seenAgents.has(agent.agent_id))
  const [firstAgent] = addedAgents
  if (firstAgent) {
    const more = addedAgents.length > 1 ? `，另 ${addedAgents.length - 1} 件` : ''
    $.ui.toast(`desk：会话内子代理（${firstAgent.agent_type}）可能卡住${more}`)
  }
}

// 会话开始时由 register.tsx 的 session.start 调用：立即刷新一次，再每 30 秒刷新。
export async function startBand($: EngineInterface): Promise<void> {
  timer?.cancel()
  await refresh($, true)
  timer = $.clock.every(REFRESH_MS, () => {
    void refresh($, false)
  })
}

export function addBand(on: On): void {
  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const current = await read($, status)
    if (e.props.hasSurvey || current === null) return next(e)

    const list = parts(current)
    if (!list.length) return next(e)

    const { Box, Text } = $.ui.resolve(e)
    const children = list.flatMap((part, i) => {
      const seg = (
        <Text color={part.color} dimColor={part.dim}>{part.text}</Text>
      )
      return i === 0 ? [seg] : [<Text dimColor>{' · '}</Text>, seg]
    })

    return <Box>{children}</Box>
  })
}
