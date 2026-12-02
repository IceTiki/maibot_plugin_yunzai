import fs from 'node:fs'
import path from 'node:path'

// Parse the literal subset used by the original help files. No JS is evaluated.
const token = /\s+|\/\/[^\r\n]*|\/\*[\s\S]*?\*\/|"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|[A-Za-z_$][\w$]*|-?\d+(?:\.\d+)?|[{}\[\]:,;=]/gy
const names = new Set(['helpCfg', 'helpList', 'style'])
const sizeLimit = 256 * 1024

function parseLiteralModule(source) {
  const parts = []
  token.lastIndex = 0
  while (token.lastIndex < source.length) {
    const match = token.exec(source)
    if (!match) throw Error('Unsupported help configuration syntax')
    if (!/^(?:\s|\/)/.test(match[0])) parts.push(match[0])
  }
  let offset = 0
  const accept = expected => parts[offset] === expected && Boolean(++offset)
  const requireToken = expected => {
    if (!accept(expected)) throw Error('Invalid help configuration')
  }
  const text = quoted => quoted.slice(1, -1).replace(
    /\\(?:u([0-9a-fA-F]{4})|(["'\\nrt]))/g,
    (_, hex, char) => hex ? String.fromCharCode(parseInt(hex, 16)) : ({n: '\n', r: '\r', t: '\t'}[char] ?? char)
  )
  function value(depth = 0) {
    if (depth > 24) throw Error('Help configuration is nested too deeply')
    if (accept('[')) {
      const result = []
      while (!accept(']')) {
        result.push(value(depth + 1))
        if (!accept(',')) {
          requireToken(']')
          break
        }
      }
      return result
    }
    if (accept('{')) {
      const result = Object.create(null)
      while (!accept('}')) {
        const key = parts[offset++]
        if (!key || !/^(?:["']|[A-Za-z_$])/.test(key)) throw Error('Invalid help field')
        requireToken(':')
        result[/^["']/.test(key) ? text(key) : key] = value(depth + 1)
        if (!accept(',')) {
          requireToken('}')
          break
        }
      }
      return result
    }
    const item = parts[offset++]
    if (item && /^["']/.test(item)) return text(item)
    if (item && /^-?\d/.test(item)) return Number(item)
    if (item === 'true' || item === 'false') return item === 'true'
    if (item === 'null') return null
    throw Error('Help values must be static')
  }
  const result = Object.create(null)
  while (offset < parts.length) {
    if (accept(';')) continue
    requireToken('export')
    requireToken('const')
    const name = parts[offset++]
    if (!names.has(name)) throw Error('Unknown help configuration export')
    requireToken('=')
    result[name] = value()
  }
  return result
}

export function readHelpFile(filename) {
  if (!filename) return {}
  try {
    if (fs.statSync(filename).size > sizeLimit) return {}
    const source = fs.readFileSync(filename, 'utf8').replace(/^\uFEFF/, '')
    const parsed = path.extname(filename) === '.json' ? JSON.parse(source) : parseLiteralModule(source)
    if (Array.isArray(parsed.helpCfg)) return {helpList: parsed.helpCfg}
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
  } catch {
    return {}
  }
}

export function staticHelp(resources, explicit) {
  const old = ['help-cfg.js', 'help-list.js']
    .map(name => path.join(resources, 'help', name))
    .find(filename => fs.existsSync(filename))
  const legacy = readHelpFile(old)
  const local = readHelpFile(explicit || path.join(resources, '..', 'config', 'help.js'))
  return {
    helpCfg: {...legacy.helpCfg, ...local.helpCfg},
    helpList: local.helpList || legacy.helpList,
  }
}
