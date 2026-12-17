import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'

const questions = [
  { id: 'T-0001', title: '一', project: '甲', question: '怎么做', rec: '照做',
    options: ['照做', '等等'], asked_at: '2026-01-01' },
  { id: 'T-0002', title: '二', project: '乙', question: '选什么', rec: '是',
    options: [], asked_at: '2026-01-02' },
]

type Reply = { stdout: string, exitCode?: number, stderr?: string }

// extra.autos: `desk autos --json` 的回复（默认 []）；extra.failCmd: 让哪个子命令退出码为 1。
function setup(on: On, data: string, answers: (string | null)[], fail = false,
  extra: { autos?: Reply, failCmd?: string } = {}) {
  const calls: string[][] = []
  const autoCalls: string[][] = []
  const prompts: string[] = []
  const logs: string[] = []
  const debugLogs: string[] = []
  const asked: { question: string, header?: string, options: string[] }[] = []
  const clock = mock.clock(on)
  on('session.cwd', () => ({ value: '/work' }))
  on('process.run', (_, e) => {
    const args = [...e.argv].slice(4)
    if (args[0] === 'autos') autoCalls.push(args)
    else calls.push(args)
    const reply: Reply = args[0] === 'asks' ? { stdout: data }
      : args[0] === 'autos' ? (extra.autos ?? { stdout: '[]' }) : { stdout: '' }
    const bad = (fail && args[0] === 'answer') || args[0] === extra.failCmd
    return { value: { exitCode: bad ? 1 : (reply.exitCode ?? 0), stdout: reply.stdout,
      stderr: bad ? '失败' : (reply.stderr ?? ''), isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('tool.call', { tool: 'AskUserQuestion' }, (_, e) => {
    const input = e as typeof e & { questions: { question: string, header?: string,
      options: (string | { label: string })[] }[] }
    const [q] = input.questions
    if (!q) return { deny: '没有问题' }
    asked.push({ question: q.question, header: q.header,
      options: q.options.map(o => typeof o === 'string' ? o : o.label) })
    const answer = answers.shift()
    if (answer === null || answer === undefined) return { deny: '取消' }
    return { result: { questions: input.questions, answers: { [q.question]: answer } } }
  })
  on('ui.log', (_, e) => {
    if (e.to === 'debug') debugLogs.push(e.text)
    else logs.push(e.text)
    return { value: undefined }
  })
  on('prompt.submit', (_, e) => {
    prompts.push(e.text)
    return { text: e.text }
  })
  return { calls, autoCalls, prompts, logs, debugLogs, asked, clock }
}

test('没有问题', async ($, on) => {
  const state = setup(on, '[]', [])
  const result = await $.command.run({ command: 'desk' })
  expect(result.text).toBe('没有等你回答的问题')
  expect(state.prompts).toEqual([])
})

test('空参数时没有问题', async ($, on) => {
  const state = setup(on, '[]', [])
  const result = await $.command.run({ command: 'desk', args: '' })
  expect(result.text).toBe('没有等你回答的问题')
  expect(state.prompts).toEqual([])
})

test('推荐和其他原话', async ($, on) => {
  const state = setup(on, JSON.stringify(questions), ['照做', '自由回答'])
  const result = await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(result.text).toContain('已记录 2 件')
  expect(result.text).toContain('已交给当前会话处理')
  expect(state.calls.slice(1)).toEqual([
    ['answer', 'T-0001', '照做'], ['log', 'T-0001', '通过 /desk 回答'],
    ['answer', 'T-0002', '自由回答'], ['log', 'T-0002', '通过 /desk 回答'],
  ])
  expect(state.prompts.length).toBe(1)
  expect(state.prompts[0]).toContain('T-0001「一」：照做')
  expect(state.prompts[0]).toContain('T-0002「二」：自由回答')
  expect(state.logs).toEqual([])
})

test('跳过不写入', async ($, on) => {
  const state = setup(on, JSON.stringify(questions.slice(0, 1)), ['先跳过'])
  const result = await $.command.run({ command: 'desk' })
  expect(result.text).toContain('跳过 1 件')
  expect(state.calls.length).toBe(1)
  expect(state.prompts).toEqual([])
})

test('取消保留之前的回答', async ($, on) => {
  const state = setup(on, JSON.stringify(questions), ['照做', null])
  const result = await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(result.text).toContain('已记录 1 件')
  expect(state.calls.length).toBe(3)
  expect(state.prompts.length).toBe(1)
})

test('回答失败', async ($, on) => {
  const state = setup(on, JSON.stringify(questions.slice(0, 1)), ['照做'], true)
  const result = await $.command.run({ command: 'desk' })
  expect(result.text).toContain('记录失败')
  expect(state.prompts).toEqual([])
})

test('错误 JSON', async ($, on) => {
  setup(on, '{', [])
  expect((await $.command.run({ command: 'desk' })).text).toContain('JSON 无效')
})

test('指定项目', async ($, on) => {
  const state = setup(on, '[]', [])
  await $.command.run({ command: 'desk', args: '项目一' })
  expect(state.calls[0]).toEqual(['asks', '--json', '--project', '项目一'])
})

test('/desk 注册被拒时说明原因，状态栏照常刷新', async ($, on) => {
  const logs: string[] = []
  const statusReads: string[][] = []
  const clock = mock.clock(on)
  on('command.register', () => ({ deny: '同名命令已存在' }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.cwd', () => ({ value: '/work' }))
  on('process.run', (_, e) => {
    const args = [...e.argv].slice(4)
    if (args[0] === 'status') statusReads.push(args)
    return { value: { exitCode: 0, stdout: args[0] === 'status'
      ? JSON.stringify({ running: [], failed: [], stalled: [], idle: [] }) : '',
      stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('ui.log', (_, e) => {
    logs.push(e.text)
    return { value: undefined }
  })
  await $.session.start({ cwd: '/work', surface: 'desktop', isInteractive: true })
  expect(logs.length).toBe(1)
  expect(logs[0]).toContain('/desk 没有注册上')
  expect(logs[0]).toContain('同名命令已存在')
  expect(statusReads.length).toBe(1)
  await clock.advance(30_000)
  expect(statusReads.length).toBe(2)
})

const AUTO = { qid: 7, ticket: 'T-7', title: '自动一', question: '要不要删旧表', answer: '不删',
  options: ['不删', '删', '先停'], rec: '不删', answered_at: '2026-11-25T02:00:00+08:00' }
const AUTO_TWO = { qid: 8, ticket: 'T-8', title: '自动二', question: '用哪个库', answer: '甲库',
  options: ['甲库', '乙库'], rec: '甲库', answered_at: '2026-11-25T02:10:00+08:00' }
const autosOf = (...items: unknown[]): Reply => ({ stdout: JSON.stringify(items) })

test('夜里自动决定：确认只调 confirm-auto，不提交给模型', async ($, on) => {
  const state = setup(on, '[]', ['确认'], false, { autos: autosOf(AUTO) })
  const result = await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(state.asked[0]?.question).toBe('自动一：要不要删旧表（夜里自动选了：不删）？')
  expect(state.asked[0]?.header).toBe('夜里自动决定 1/1')
  expect(state.asked[0]?.options).toEqual(['确认', '删', '先停', '先跳过'])
  expect(state.calls.slice(1)).toEqual([['confirm-auto', '7']])
  expect(result.text).toContain('夜里的自动决定：确认 1 件，改了 0 件，跳过 0 件')
  expect(result.text).not.toContain('已交给当前会话处理')
  expect(state.prompts).toEqual([])
})

test('夜里自动决定：选别的选项走 reanswer，并交给模型', async ($, on) => {
  const state = setup(on, '[]', ['删'], false, { autos: autosOf(AUTO) })
  const result = await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(state.calls.slice(1)).toEqual([['reanswer', '7', '删']])
  expect(result.text).toContain('夜里的自动决定：确认 0 件，改了 1 件，跳过 0 件')
  expect(result.text).toContain('已交给当前会话处理')
  expect(state.prompts.length).toBe(1)
  expect(state.prompts[0]).toContain('我刚用 /desk 回答了待办，其中标注的是改掉夜里自动做的决定')
  expect(state.prompts[0]).toContain('7「自动一」（改了夜里自动做的决定）：删')
})

test('夜里自动决定：打字改回答走 reanswer，原文照传', async ($, on) => {
  const state = setup(on, '[]', ['换成乙库'], false, { autos: autosOf(AUTO_TWO) })
  await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(state.calls.slice(1)).toEqual([['reanswer', '8', '换成乙库']])
  expect(state.prompts[0]).toContain('8「自动二」（改了夜里自动做的决定）：换成乙库')
})

test('夜里自动决定：打字与原回答相同时视为确认', async ($, on) => {
  const state = setup(on, '[]', ['不删'], false, { autos: autosOf(AUTO) })
  const result = await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(state.calls.slice(1)).toEqual([['confirm-auto', '7']])
  expect(result.text).toContain('确认 1 件，改了 0 件')
})

test('夜里自动决定：选项去掉与回答相同的、重复的和保留字', async ($, on) => {
  const dup = { ...AUTO, options: ['不删', '删', '删', '确认', '先跳过', '先停', '别的'] }
  const state = setup(on, '[]', ['确认'], false, { autos: autosOf(dup) })
  await $.command.run({ command: 'desk' })
  expect(state.asked[0]?.options).toEqual(['确认', '删', '先停', '先跳过'])
})

test('夜里自动决定：先跳过不动', async ($, on) => {
  const state = setup(on, '[]', ['先跳过'], false, { autos: autosOf(AUTO) })
  const result = await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(state.calls.slice(1)).toEqual([])
  expect(result.text).toContain('夜里的自动决定：确认 0 件，改了 0 件，跳过 1 件')
  expect(state.prompts).toEqual([])
})

test('夜里自动决定：Esc 停止，已做的照常生效', async ($, on) => {
  const state = setup(on, '[]', ['确认', null], false, { autos: autosOf(AUTO, AUTO_TWO) })
  const result = await $.command.run({ command: 'desk' })
  expect(state.asked.length).toBe(2)
  expect(state.calls.slice(1)).toEqual([['confirm-auto', '7']])
  expect(result.text).toContain('夜里的自动决定：确认 1 件，改了 0 件，跳过 0 件')
})

test('夜里自动决定：desk autos 失败时跳过、不打扰，记 debug 日志', async ($, on) => {
  const state = setup(on, JSON.stringify([]), [], false,
    { autos: { stdout: '', exitCode: 2, stderr: 'unknown command' } })
  const result = await $.command.run({ command: 'desk' })
  expect(result.text).toBe('没有等你回答的问题')
  expect(state.asked).toEqual([])
  expect(state.logs).toEqual([])
  expect(state.debugLogs.some(l => /退出码 2/.test(l))).toBe(true)
})

test('夜里自动决定：desk autos 输出坏 JSON 时跳过', async ($, on) => {
  const state = setup(on, '[]', [], false, { autos: { stdout: '{' } })
  expect((await $.command.run({ command: 'desk' })).text).toBe('没有等你回答的问题')
  expect(state.debugLogs.some(l => /JSON/.test(l))).toBe(true)
  expect(state.asked).toEqual([])
})

test('夜里自动决定：desk autos 输出不是数组时跳过', async ($, on) => {
  const state = setup(on, '[]', [], false, { autos: { stdout: '{"qid":1}' } })
  expect((await $.command.run({ command: 'desk' })).text).toBe('没有等你回答的问题')
  expect(state.debugLogs.some(l => /不是数组/.test(l))).toBe(true)
  expect(state.asked).toEqual([])
})

test('夜里自动决定：确认失败计入失败，不计入确认数', async ($, on) => {
  const state = setup(on, '[]', ['确认'], false,
    { autos: autosOf(AUTO), failCmd: 'confirm-auto' })
  const result = await $.command.run({ command: 'desk' })
  expect(result.text).toContain('确认失败')
  expect(result.text).toContain('夜里的自动决定：确认 0 件，改了 0 件，跳过 0 件')
  expect(state.prompts).toEqual([])
})

test('夜里自动决定：改回答失败时不交给模型', async ($, on) => {
  const state = setup(on, '[]', ['删'], false,
    { autos: autosOf(AUTO), failCmd: 'reanswer' })
  const result = await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(result.text).toContain('改回答失败')
  expect(result.text).toContain('改了 0 件')
  expect(state.prompts).toEqual([])
})

test('没有待办问题时，只有自动决定也照常处理', async ($, on) => {
  const state = setup(on, '[]', ['确认'], false, { autos: autosOf(AUTO) })
  const result = await $.command.run({ command: 'desk' })
  expect(result.text).not.toContain('没有等你回答的问题')
  expect(result.text).toBe('夜里的自动决定：确认 1 件，改了 0 件，跳过 0 件')
  expect(state.calls.slice(1)).toEqual([['confirm-auto', '7']])
})

test('待办和自动决定合并为一条提交', async ($, on) => {
  const state = setup(on, JSON.stringify(questions.slice(0, 1)), ['照做', '删'], false,
    { autos: autosOf(AUTO) })
  const result = await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(result.text).toContain('已记录 1 件，跳过 0 件')
  expect(result.text).toContain('夜里的自动决定：确认 0 件，改了 1 件，跳过 0 件')
  expect(state.prompts.length).toBe(1)
  expect(state.prompts[0]).toContain('- T-0001「一」：照做')
  expect(state.prompts[0]).toContain('- 7「自动一」（改了夜里自动做的决定）：删')
})

test('只有待办、没有自动决定时提交文案不变', async ($, on) => {
  const state = setup(on, JSON.stringify(questions.slice(0, 1)), ['照做'])
  const result = await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(result.text).not.toContain('夜里的自动决定')
  expect(state.prompts[0]?.startsWith('我刚用 /desk 回答了以下待办，请按回答逐件处理')).toBe(true)
  expect(state.prompts[0]).not.toContain('改掉夜里自动做的决定')
})

test('待办里按 Esc 后直接结束，不读取也不询问夜里的自动决定，已答的照常提交', async ($, on) => {
  const state = setup(on, JSON.stringify(questions), ['照做', null], false, { autos: autosOf(AUTO) })
  const result = await $.command.run({ command: 'desk' })
  await state.clock.settle()
  expect(state.autoCalls).toEqual([])
  expect(state.asked.length).toBe(2)
  expect(state.asked.some(a => a.question.includes('夜里自动选了'))).toBe(false)
  expect(state.calls.slice(1)).toEqual([['answer', 'T-0001', '照做'], ['log', 'T-0001', '通过 /desk 回答']])
  expect(result.text).toContain('已记录 1 件')
  expect(result.text).not.toContain('夜里的自动决定')
  expect(state.prompts.length).toBe(1)
  expect(state.prompts[0]).toContain('T-0001「一」：照做')
  expect(state.prompts[0]).not.toContain('改了夜里自动做的决定')
})
