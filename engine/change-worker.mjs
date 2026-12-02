import { Console } from 'node:console'
import { createInterface } from 'node:readline'

// stdout carries one JSON response for each request, including invalid commands.
globalThis.logger = globalThis.console = new Console(process.stderr)
for (const game of ['gs', 'sr']) {
  for (const kind of ['character', 'weapon', 'artifact']) {
    await import(`./runtime/resources/meta-${game}/${kind}/index.js`)
  }
}
const { default: change } = await import('./profile-change.mjs')
const input = createInterface({ input: process.stdin, crlfDelay: Infinity })
for await (const line of input) {
  let reply
  try {
    const { text, aliases } = JSON.parse(line)
    reply = { result: change.matchMsg(text, aliases) || null }
  } catch {
    reply = { error: true }
  }
  await new Promise((resolve, reject) => {
    process.stdout.write(JSON.stringify(reply) + '\n', error => error ? reject(error) : resolve())
  })
}
