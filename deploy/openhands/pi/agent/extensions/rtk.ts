import type { ExtensionAPI } from '@earendil-works/pi-coding-agent'

export default function rtk(pi: ExtensionAPI) {
  pi.on('tool_call', async (event, ctx) => {
    if (event.toolName !== 'bash' || process.env.RTK_DISABLED === '1') return
    const command = event.input.command
    if (typeof command !== 'string' || !command.trim() || command.startsWith('rtk ')) return
    try {
      const result = await pi.exec('rtk', ['rewrite', '--', command], {
        timeout: 2000, signal: ctx.signal,
      })
      if (!result.killed && [0, 3].includes(result.code) && result.stdout.trim()) {
        event.input.command = result.stdout.trim()
      }
    } catch {
      console.warn('RTK unavailable; passing through bash command')
    }
  })
}
