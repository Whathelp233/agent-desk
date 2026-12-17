// desk 命令的调用方式：/desk 和执行状态条共用，改这里两边同时生效。
const SHELL = 'exec "${DESK_BIN:-$HOME/.local/bin/desk}" "$@"'

export const deskArgv = (args: readonly string[]): string[] =>
  ['sh', '-c', SHELL, 'desk', ...args]
