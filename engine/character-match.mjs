import { Format, Meta } from './runtime/components/index.js'
import { Character } from './runtime/models/index.js'

export function matchCharacter (name, game = 'gs', aliases) {
  if (!aliases || typeof name !== 'string' || !['gs', 'sr'].includes(game)) {
    return Character.get(name, game)
  }
  const key = name.trim().toLowerCase()
  // Character.get recognizes explicit Traveler elements before consulting Meta.
  const traveler = /旅行者|主角?|空|荧|爷/g
  if (game === 'gs' && traveler.test(key) && Format.elem(key.replace(traveler, ''), '')) {
    return Character.get(key, game)
  }
  for (const current of [game, game === 'gs' ? 'sr' : 'gs']) {
    const meta = Meta.create(current, 'char')
    if (Object.hasOwn(meta.data, key)) return Character.get(key, current)
    const custom = aliases[current]
    if (custom && Object.hasOwn(custom, key) && typeof custom[key] === 'string') {
      const character = Character.get(custom[key], current)
      if (character?.game === current) return character
    }
    if (meta.getId(key)) return Character.get(key, current)
  }
  return Character.get(key, game)
}
