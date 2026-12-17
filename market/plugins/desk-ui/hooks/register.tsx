import type { EngineInterface, ProcessRunResult, Register } from 'claude-code'

import type { DeskAuto } from '../types'
import { addBand, startBand } from './band'
import { deskArgv } from './desk'

type Question = {
  id: string
  title: string
  question: string
  rec: string
  options: string[]
}

type Run = (args: string[]) => Promise<ProcessRunResult>

const SUBMIT_RULES = '（每件先 desk claim；照当前环境的规则做，例如推送前先给我看改动；'
  + '做完 desk done 或 desk report；做不了 desk report blocked 写原因）'

// `desk autos --json` 读取失败（旧版 desk 没有这个命令、退出码非 0、JSON 坏）时返回 []，只记 debug 日志。
async function readAutos($: EngineInterface, run: Run): Promise<DeskAuto[]> {
  try {
    const result = await run(['autos', '--json'])
    if (result.exitCode !== 0) {
      $.ui.log(`夜里的自动决定读取失败：退出码 ${result.exitCode} ${result.stderr.trim()}`,
        { to: 'debug' })
      return []
    }
    const data: unknown = JSON.parse(result.stdout)
    if (!Array.isArray(data)) throw new Error('不是数组')
    return data.map(item => {
      const auto = item as Partial<DeskAuto>
      if (!Number.isInteger(auto.qid) || typeof auto.title !== 'string'
        || typeof auto.question !== 'string' || typeof auto.answer !== 'string') {
        throw new Error(`字段不完整 ${JSON.stringify(item)}`)
      }
      return { ...auto, options: Array.isArray(auto.options) ? auto.options : [] } as DeskAuto
    })
  } catch (error) {
    $.ui.log(`夜里的自动决定读取失败：${String(error)}`, { to: 'debug' })
    return []
  }
}

export const register: Register = on => {
  addBand(on)

  on('session.start', async ($, e, next) => {
    try {
      await $.command.register({ name: 'desk', description: '直接回答 desk 待办',
        isTerminalOnly: true })
    } catch (error) {
      $.ui.log(`/desk 没有注册上，本会话里不能用 /desk 回答待办。原因：${String(error)}`)
    }
    await startBand($)
    return next(e)
  })

  on('command.run', { command: 'desk' }, async ($, e) => {
    const cwd = await $.session.cwd()
    const run = (args: string[]) => $.process.run(deskArgv(args), { cwd })
    const display = (text: string) => ({ text, isTextDisplayOnly: true as const })
    let questions: Question[]
    try {
      const project = (e.args ?? '').trim()
      const result = await run(['asks', '--json', ...(project ? ['--project', project]
        : ['--cwd', cwd])])
      if (result.exitCode !== 0) {
        return display(`读取待办失败：${result.stderr.split('\n').slice(0, 3).join(' ')}`)
      }
      try {
        questions = JSON.parse(result.stdout)
        if (!Array.isArray(questions)) throw new Error('不是数组')
      } catch {
        return display(`读取待办失败：JSON 无效 ${result.stderr.split('\n').slice(0, 3).join(' ')}`)
      }
    } catch (error) {
      return display(`读取待办失败：${String(error)}`)
    }

    const answered: { question: Question, answer: string }[] = []
    const failures: string[] = []
    let skipped = 0
    let stoppedByUser = false
    for (const [index, question] of questions.entries()) {
      const options = [question.rec, ...question.options.filter(
        (option, i, list) => option !== question.rec && option !== '先跳过'
          && list.indexOf(option) === i,
      ).slice(0, 2), '先跳过']
      let text = `${question.title}：${question.question}（推荐：${question.rec}）`
      if (!/[?？]$/.test(text)) text += '？'
      let answer: string
      try {
        answer = await $.ui.ask(text, { header: `第 ${index + 1}/${questions.length} 件`, options })
      } catch {
        // Esc 的意思是"这次不问了"：结束，不再问夜里的自动决定。
        stoppedByUser = true
        break
      }
      if (answer === '先跳过') {
        skipped++
        continue
      }
      try {
        const result = await run(['answer', question.id, answer])
        if (result.exitCode !== 0) {
          failures.push(`${question.title}：记录失败 ${result.stderr.trim()}`)
          continue
        }
        answered.push({ question, answer })
        const logged = await run(['log', question.id, '通过 /desk 回答'])
        if (logged.exitCode !== 0) failures.push(`${question.title}：日志失败 ${logged.stderr.trim()}`)
      } catch (error) {
        failures.push(`${question.title}：记录或日志失败 ${String(error)}`)
      }
    }

    // 夜里自动做的决定：逐件让用户确认，或改成别的回答。待办里按过 Esc 则不读取。
    // 循环里按 Esc 停止这一段，已做的照常生效。
    const autos = stoppedByUser ? [] : await readAutos($, run)
    const reanswered: { auto: DeskAuto, answer: string }[] = []
    const autoTally = { confirmed: 0, changed: 0, skipped: 0 }
    for (const [index, auto] of autos.entries()) {
      const others = auto.options.filter((option, i, list) => option !== auto.answer
        && option !== '确认' && option !== '先跳过' && list.indexOf(option) === i).slice(0, 2)
      let text = `${auto.title}：${auto.question}（夜里自动选了：${auto.answer}）`
      if (!/[?？]$/.test(text)) text += '？'
      let picked: string
      try {
        picked = await $.ui.ask(text, {
          header: `夜里自动决定 ${index + 1}/${autos.length}`,
          options: ['确认', ...others, '先跳过'],
        })
      } catch {
        break
      }
      if (picked === '先跳过') {
        autoTally.skipped++
        continue
      }
      try {
        if (picked === '确认' || picked === auto.answer) {
          const result = await run(['confirm-auto', String(auto.qid)])
          if (result.exitCode !== 0) {
            failures.push(`${auto.title}：确认失败 ${result.stderr.trim()}`)
            continue
          }
          autoTally.confirmed++
        } else {
          const result = await run(['reanswer', String(auto.qid), picked])
          if (result.exitCode !== 0) {
            failures.push(`${auto.title}：改回答失败 ${result.stderr.trim()}`)
            continue
          }
          autoTally.changed++
          reanswered.push({ auto, answer: picked })
        }
      } catch (error) {
        failures.push(`${auto.title}：自动决定处理失败 ${String(error)}`)
      }
    }

    const submitted = answered.length + reanswered.length
    if (submitted) {
      const lines = [
        ...answered.map(({ question, answer }) =>
          `- ${question.id}「${question.title}」：${answer}`),
        ...reanswered.map(({ auto, answer }) =>
          `- ${auto.qid}「${auto.title}」（改了夜里自动做的决定）：${answer}`),
      ]
      const head = reanswered.length
        ? `我刚用 /desk 回答了待办，其中标注的是改掉夜里自动做的决定，请按最新回答逐件处理${SUBMIT_RULES}：`
        : `我刚用 /desk 回答了以下待办，请按回答逐件处理${SUBMIT_RULES}：`
      // 不在本钩子里提交，也不等待：宿主拒绝在 command.run 钩子内提交
      // （它会等待本钩子占着的那一轮）。用定时器在本钩子返回后提交。
      $.clock.after(0, () => $.prompt.submit({
        text: head + '\n' + lines.join('\n'),
      }).then(result => {
        if (result.drop) $.ui.log(`/desk 提交处理请求被丢弃：${result.drop}`)
      }, error => {
        $.ui.log(`/desk 提交处理请求失败：${String(error)}`)
      }))
    }

    if (!questions.length && !autos.length) return display('没有等你回答的问题')
    return display([
      ...(questions.length ? [`已记录 ${answered.length} 件，跳过 ${skipped} 件`] : []),
      ...(autos.length ? [`夜里的自动决定：确认 ${autoTally.confirmed} 件，`
        + `改了 ${autoTally.changed} 件，跳过 ${autoTally.skipped} 件`] : []),
      ...answered.map(({ question, answer }) => `${question.title}：${answer}`),
      ...reanswered.map(({ auto, answer }) => `${auto.title}：${answer}`),
      ...(submitted ? ['已交给当前会话处理'] : []),
      ...failures,
    ].join('\n'))
  })
}
