import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'

const EMPTY = { running: [], failed: [], stalled: [], idle: [] }
const BAD = { ticket: 'T-2', title: '坏掉的任务', exit_code: 3 }
const NEW = { ticket: 'T-9', title: '又坏了', exit_code: 1 }

const BAND = {
  plugin: 'desk-ui',
  component: 'AbovePrompt',
  props: {
    hasSurvey: false,
    isCollapsed: false,
    isWorking: false,
    maxRows: 4,
    bodyColumns: 80,
    scroll: { offset: 0, bodyRows: 4 },
    view: {},
  },
} as const

type Reply = { stdout: string, exitCode?: number, stderr?: string }

function setup(on: On, reply: () => Reply) {
  const logs: { text: string, to: string | undefined }[] = []
  const toasts: string[] = []
  const clock = mock.clock(on)
  on('command.register', () => ({ value: { command: 'desk' } }))
  on('session.cwd', () => ({ value: '/work' }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('process.run', (_, e) => {
    const args = [...e.argv].slice(4)
    const answer = args[0] === 'status' ? reply() : { stdout: '' }
    return { value: { exitCode: answer.exitCode ?? 0, stdout: answer.stdout,
      stderr: answer.stderr ?? '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('ui.log', (_, e) => {
    logs.push({ text: e.text, to: e.to })
    return { value: undefined }
  })
  on('ui.toast', (_, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  return { logs, toasts, clock }
}

const START = { cwd: '/work', surface: 'desktop' as const, isInteractive: true }

test('四类都空时不画状态行', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify(EMPTY) }))
  await $.session.start(START)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    expect(await ui.find({ type: 'Text', text: /执行中|失败|卡住|没人做/ })).toBeUndefined()
    await ui.unmount()
  }
})

test('有失败和执行中时显示计数，不显示工单号', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({
    ...EMPTY,
    running: [{ ticket: 'T-1', title: '跑着', name: 'codex-x', minutes: 12 }],
    failed: [BAD],
  }) }))
  await $.session.start(START)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    expect((await ui.find({ type: 'Text', text: /失败 1/ }))?.text).toBe('失败 1：坏掉的任务')
    expect((await ui.find({ type: 'Text', text: /执行中 1/ }))?.text).toBe('执行中 1')
    expect(await ui.find({ type: 'Text', text: /T-\d/ })).toBeUndefined()
    await ui.unmount()
  }
})

test('标题超过 16 个字截断', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({
    ...EMPTY,
    stalled: [{ ticket: 'T-3', title: '一二三四五六七八九十一二三四五六七八', minutes: 25 }],
  }) }))
  await $.session.start(START)

  const ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /卡住 1/ }))?.text)
    .toBe('卡住 1：一二三四五六七八九十一二三四五六…')
  await ui.unmount()
})

test('调查问卷在场时让位', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, failed: [BAD] }) }))
  await $.session.start(START)

  const ui = await $.ui.mount({ ...BAND, surface: 'desktop',
    props: { ...BAND.props, hasSurvey: true } })
  expect(await ui.find({ type: 'Text', text: /失败 1/ })).toBeUndefined()
  await ui.unmount()
})

test('首次刷新不弹 toast，之后只对新出现的问题弹一次', async ($, on) => {
  let failed: unknown[] = [BAD]
  const state = setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, failed }) }))
  await $.session.start(START)
  expect(state.toasts).toEqual([])

  failed = [BAD, NEW]
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual(['desk：又坏了 后台任务失败'])

  await state.clock.advance(30_000)
  expect(state.toasts).toEqual(['desk：又坏了 后台任务失败'])
})

test('desk 返回坏 JSON 时保留上次结果、不弹 toast', async ($, on) => {
  let reply: Reply = { stdout: JSON.stringify({ ...EMPTY, failed: [BAD] }) }
  const state = setup(on, () => reply)
  await $.session.start(START)

  reply = { stdout: '{' }
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual([])
  expect(state.logs.some(l => l.to === 'debug' && /JSON 无效/.test(l.text))).toBe(true)

  const ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /失败 1/ }))?.text).toBe('失败 1：坏掉的任务')
  await ui.unmount()

  reply = { stdout: JSON.stringify({ ...EMPTY, failed: [BAD, NEW] }) }
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual(['desk：又坏了 后台任务失败'])
})

test('desk 退出码非 0（例如未安装）时保留上次结果', async ($, on) => {
  let reply: Reply = { stdout: JSON.stringify({ ...EMPTY, idle: [BAD] }) }
  const state = setup(on, () => reply)
  await $.session.start(START)

  reply = { stdout: '', exitCode: 127, stderr: 'desk: not found' }
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual([])
  expect(state.logs.some(l => l.to === 'debug' && /退出码 127/.test(l.text))).toBe(true)

  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /没人做 1/ }))?.text).toBe('没人做 1：坏掉的任务')
  await ui.unmount()
})

const QUEUED = { ticket: 'T-5', title: '排队中的任务', name: 'codex-x', lock: 'container', minutes: 3 }
const UNCLAIMED = { ticket: 'T-6', title: '答完没人接', minutes: 45 }
const UNCLAIMED_NEW = { ticket: 'T-7', title: '又答完了', minutes: 2 }

test('旧版 desk 没有 queued 和 unclaimed 字段时照常显示', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, failed: [BAD], running: [] }) }))
  await $.session.start(START)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    expect((await ui.find({ type: 'Text', text: /失败 1/ }))?.text).toBe('失败 1：坏掉的任务')
    expect(await ui.find({ type: 'Text', text: /排队|没人接手/ })).toBeUndefined()
    await ui.unmount()
  }
})

test('有排队时显示排队数量', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, queued: [QUEUED] }) }))
  await $.session.start(START)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    expect((await ui.find({ type: 'Text', text: /排队 1/ }))?.text).toBe('排队 1')
    expect(await ui.find({ type: 'Text', text: /T-\d/ })).toBeUndefined()
    await ui.unmount()
  }
})

test('有没人接手时显示，新增时弹 toast；排队新增不弹', async ($, on) => {
  let unclaimed: unknown[] = [UNCLAIMED]
  let queued: unknown[] = []
  const state = setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, unclaimed, queued }) }))
  await $.session.start(START)
  expect(state.toasts).toEqual([])

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    expect((await ui.find({ type: 'Text', text: /没人接手 1/ }))?.text)
      .toBe('没人接手 1：答完没人接')
    await ui.unmount()
  }

  queued = [QUEUED]
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual([])

  unclaimed = [UNCLAIMED, UNCLAIMED_NEW]
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual(['desk：又答完了 已答没人接手'])

  await state.clock.advance(30_000)
  expect(state.toasts).toEqual(['desk：又答完了 已答没人接手'])
})

test('queued 不是数组时保留上次结果、不弹 toast', async ($, on) => {
  let reply: Reply = { stdout: JSON.stringify({ ...EMPTY, queued: [QUEUED] }) }
  const state = setup(on, () => reply)
  await $.session.start(START)

  reply = { stdout: JSON.stringify({ ...EMPTY, queued: 'T-5' }) }
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual([])
  expect(state.logs.some(l => l.to === 'debug' && /queued 不是数组/.test(l.text))).toBe(true)

  const ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /排队 1/ }))?.text).toBe('排队 1')
  await ui.unmount()
})

test('unclaimed 不是数组时保留上次结果', async ($, on) => {
  let reply: Reply = { stdout: JSON.stringify({ ...EMPTY, unclaimed: [UNCLAIMED] }) }
  const state = setup(on, () => reply)
  await $.session.start(START)

  reply = { stdout: JSON.stringify({ ...EMPTY, unclaimed: null }) }
  await state.clock.advance(30_000)
  expect(state.logs.some(l => l.to === 'debug' && /unclaimed 不是数组/.test(l.text))).toBe(true)

  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /没人接手 1/ }))?.text).toBe('没人接手 1：答完没人接')
  await ui.unmount()
})

test('显示顺序：失败、卡住、没人做、没人接手、执行中、排队', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({
    running: [{ ticket: 'T-1', title: '跑着' }],
    failed: [BAD],
    stalled: [{ ticket: 'T-3', title: '卡住的', minutes: 25 }],
    idle: [{ ticket: 'T-4', title: '没人做的', minutes: 10 }],
    unclaimed: [UNCLAIMED],
    queued: [QUEUED],
  }) }))
  await $.session.start(START)

  const ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  const texts = (await ui.findAll({ type: 'Text' })).map(t => t.text)
  const labels = ['失败 1', '卡住 1', '没人做 1', '没人接手 1', '执行中 1', '排队 1']
  const index = labels.map(label => texts.findIndex(t => t?.startsWith(label)))
  expect(index.every(i => i >= 0)).toBe(true)
  expect([...index].sort((a, b) => a - b)).toEqual(index)
  await ui.unmount()
})

const AP_ON = { on: true, until: '2026-11-26T08:00:00+08:00', projects: [] }
const pad2 = (n: number) => String(n).padStart(2, '0')
// 期望文字按本机本地时间算，与测试机的时区无关。
const AP_LABEL = (() => {
  const end = new Date(AP_ON.until)
  return `自动档到 ${pad2(end.getHours())}:${pad2(end.getMinutes())}`
})()

test('自动档开着时最前面显示到几点，其余段照常', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, failed: [BAD], autopilot: AP_ON }) }))
  await $.session.start(START)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    const texts = (await ui.findAll({ type: 'Text' })).map(t => t.text)
    expect(texts[0]).toBe(AP_LABEL)
    expect((await ui.find({ type: 'Text', text: /失败 1/ }))?.text).toBe('失败 1：坏掉的任务')
    expect(texts.indexOf(AP_LABEL)).toBeLessThan(texts.findIndex(t => t?.startsWith('失败 1')))
    await ui.unmount()
  }
})

test('只有自动档一段时也画状态行', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, autopilot: AP_ON }) }))
  await $.session.start(START)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    expect((await ui.find({ type: 'Text', text: /自动档到/ }))?.text).toBe(AP_LABEL)
    await ui.unmount()
  }
})

test('自动档关着或字段缺失时不显示', async ($, on) => {
  let reply: Reply = { stdout: JSON.stringify({ ...EMPTY, failed: [BAD], autopilot: { ...AP_ON, on: false } }) }
  const state = setup(on, () => reply)
  await $.session.start(START)

  const ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /自动档/ })).toBeUndefined()
  expect((await ui.find({ type: 'Text', text: /失败 1/ }))?.text).toBe('失败 1：坏掉的任务')
  await ui.unmount()

  reply = { stdout: JSON.stringify({ ...EMPTY, failed: [BAD] }) }
  await state.clock.advance(30_000)
  const ui2 = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await ui2.find({ type: 'Text', text: /自动档/ })).toBeUndefined()
  expect((await ui2.find({ type: 'Text', text: /失败 1/ }))?.text).toBe('失败 1：坏掉的任务')
  await ui2.unmount()
})

test('自动档格式不对时当关闭，不影响其他段', async ($, on) => {
  const bad = [
    { on: 'yes', until: AP_ON.until },
    { on: true, until: 'not-a-time' },
    { on: true },
    { on: true, until: 1_700_000_000 },
    null,
    'on',
  ]
  let autopilot: unknown = bad[0]
  const state = setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, idle: [BAD], autopilot }) }))
  await $.session.start(START)

  for (const value of bad) {
    autopilot = value
    await state.clock.advance(30_000)
    const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
    expect(await ui.find({ type: 'Text', text: /自动档/ })).toBeUndefined()
    expect((await ui.find({ type: 'Text', text: /没人做 1/ }))?.text).toBe('没人做 1：坏掉的任务')
    await ui.unmount()
  }
})

test('自动档段用醒目但非红色的颜色', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, failed: [BAD], autopilot: AP_ON }) }))
  await $.session.start(START)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    const found = await ui.find({ type: 'Text', text: /自动档到/ })
    expect(found?.props.color).toBe('suggestion')
    expect(found?.props.dimColor).toBeUndefined()
    const failed = await ui.find({ type: 'Text', text: /失败 1/ })
    expect(failed?.props.color).toBe('error')
    await ui.unmount()
  }
})

const RUNNING_AGENT = { session: 's1', agent_id: 'a650', agent_type: 'general-purpose', idle_minutes: 3, stalled: false }
const STALLED_AGENT = { session: 's1', agent_id: 'a711', agent_type: 'Explore', idle_minutes: 25, stalled: true }
const STALLED_AGENT_NEW = { session: 's2', agent_id: 'a802', agent_type: 'Plan', idle_minutes: 30, stalled: true }

test('子代理字段缺失或为空时不显示', async ($, on) => {
  let reply: Reply = { stdout: JSON.stringify({ ...EMPTY, failed: [BAD] }) }
  const state = setup(on, () => reply)
  await $.session.start(START)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    expect(await ui.find({ type: 'Text', text: /子代理/ })).toBeUndefined()
    expect((await ui.find({ type: 'Text', text: /失败 1/ }))?.text).toBe('失败 1：坏掉的任务')
    await ui.unmount()
  }

  reply = { stdout: JSON.stringify({ ...EMPTY, failed: [BAD], subagents: [] }) }
  await state.clock.advance(30_000)
  const ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /子代理/ })).toBeUndefined()
  await ui.unmount()
  expect(state.toasts).toEqual([])
})

test('有运行中和卡住的子代理时，显示与顺序正确', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({
    ...EMPTY,
    idle: [BAD],
    unclaimed: [UNCLAIMED],
    running: [{ ticket: 'T-1', title: '跑着' }],
    queued: [QUEUED],
    subagents: [RUNNING_AGENT, STALLED_AGENT],
  }) }))
  await $.session.start(START)

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    const stalled = await ui.find({ type: 'Text', text: /子代理卡住 1/ })
    expect(stalled?.text).toBe('子代理卡住 1')
    expect(stalled?.props.color).toBe('warning')
    expect(stalled?.props.dimColor).toBeUndefined()
    const running = await ui.find({ type: 'Text', text: /^子代理 2$/ })
    expect(running?.text).toBe('子代理 2')
    expect(running?.props.dimColor).toBe(true)

    const texts = (await ui.findAll({ type: 'Text' })).map(t => t.text)
    const labels = ['没人做 1', '没人接手 1', '子代理卡住 1', '执行中 1', '子代理 2', '排队 1']
    const index = labels.map(label => texts.findIndex(t => t === label || t?.startsWith(label)))
    expect(index.every(i => i >= 0)).toBe(true)
    expect([...index].sort((a, b) => a - b)).toEqual(index)
    await ui.unmount()
  }
})

test('只有运行中的子代理时不显示卡住段', async ($, on) => {
  setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, subagents: [RUNNING_AGENT] }) }))
  await $.session.start(START)

  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /子代理 1/ }))?.text).toBe('子代理 1')
  expect(await ui.find({ type: 'Text', text: /卡住/ })).toBeUndefined()
  await ui.unmount()
})

test('卡住的子代理新增时第二次刷新弹一次 toast，第三次不再弹', async ($, on) => {
  let subagents: unknown[] = [RUNNING_AGENT]
  const state = setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, subagents }) }))
  await $.session.start(START)
  expect(state.toasts).toEqual([])

  subagents = [RUNNING_AGENT, STALLED_AGENT]
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual(['desk：会话内子代理（Explore）可能卡住'])

  await state.clock.advance(30_000)
  expect(state.toasts).toEqual(['desk：会话内子代理（Explore）可能卡住'])
})

test('首次刷新时已经卡住的子代理不弹 toast', async ($, on) => {
  const state = setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, subagents: [STALLED_AGENT] }) }))
  await $.session.start(START)
  expect(state.toasts).toEqual([])

  const ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /子代理卡住 1/ }))?.text).toBe('子代理卡住 1')
  await ui.unmount()
})

test('同一刷新里新增多个卡住的子代理，只弹一条并注明另几件', async ($, on) => {
  let subagents: unknown[] = []
  const state = setup(on, () => ({ stdout: JSON.stringify({ ...EMPTY, subagents }) }))
  await $.session.start(START)

  subagents = [STALLED_AGENT, STALLED_AGENT_NEW]
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual(['desk：会话内子代理（Explore）可能卡住，另 1 件'])
})

test('子代理 subagents 不是数组时保留上次结果、不弹 toast', async ($, on) => {
  let reply: Reply = { stdout: JSON.stringify({ ...EMPTY, subagents: [RUNNING_AGENT, STALLED_AGENT] }) }
  const state = setup(on, () => reply)
  await $.session.start(START)

  reply = { stdout: JSON.stringify({ ...EMPTY, subagents: 'a650' }) }
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual([])
  expect(state.logs.some(l => l.to === 'debug' && /subagents 不是数组/.test(l.text))).toBe(true)

  const ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /子代理卡住 1/ }))?.text).toBe('子代理卡住 1')
  expect((await ui.find({ type: 'Text', text: /^子代理 2$/ }))?.text).toBe('子代理 2')
  await ui.unmount()

  reply = { stdout: JSON.stringify({ ...EMPTY, subagents: [RUNNING_AGENT, STALLED_AGENT, STALLED_AGENT_NEW] }) }
  await state.clock.advance(30_000)
  expect(state.toasts).toEqual(['desk：会话内子代理（Plan）可能卡住'])
})

test('子代理列表里有非对象的项时保留上次结果', async ($, on) => {
  let reply: Reply = { stdout: JSON.stringify({ ...EMPTY, subagents: [RUNNING_AGENT] }) }
  const state = setup(on, () => reply)
  await $.session.start(START)

  reply = { stdout: JSON.stringify({ ...EMPTY, subagents: [null] }) }
  await state.clock.advance(30_000)
  expect(state.logs.some(l => l.to === 'debug' && /subagents 里有不是对象的项/.test(l.text))).toBe(true)

  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /子代理 1/ }))?.text).toBe('子代理 1')
  await ui.unmount()
})
