import { Avatar } from './runtime/models/index.js'

const adapters = {
  gs: { miao: 'MiaoApi', enka: 'EnkaApi', mgg: 'MggApi', hutao: 'HutaoApi' },
  sr: { miao: 'MiaoApi', homo: 'HomoApi', avocado: 'AvocadoApi', enkaHSR: 'EnkaHSRApi' }
}

const publicHeaderFields = ['name', 'level', 'word', 'face', 'card', 'sign']

export async function normalizeShowcase({ provider, game, uid, payload }) {
  const failure = (error, ttl) => ({ avatars: {}, ttl, error })
  if (!Object.hasOwn(adapters, game) || !Object.hasOwn(adapters[game], provider)) {
    return failure('error', 60)
  }
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    return failure('error', 60)
  }
  // Enka-compatible adapters log provider errors to stdout, which carries the worker JSON.
  if (game === 'gs' && provider !== 'miao' && !payload.playerInfo) {
    return failure('error', 60)
  }

  if (provider === 'enkaHSR' && payload.detailInfo?.assistAvatarDetail) {
    const assist = payload.detailInfo.assistAvatarDetail
    const id = assist.avatarId ?? assist.AvatarID
    if (id != null) {
      // The upstream adapter indexes support by AvatarID and converts it by avatarId.
      payload = {
        ...payload,
        detailInfo: {
          ...payload.detailInfo, assistAvatarDetail: { ...assist, avatarId: id, AvatarID: id }
        }
      }
    }
  }

  const { default: adapter } = await import('./runtime/models/serv/api/' + adapters[game][provider] + '.js')
  let responseError
  const response = await adapter.response(payload, {
    err(error, ttl) {
      responseError = failure(error === 'empty' ? 'empty' : 'error', ttl)
      return false
    }
  }, game)
  if (responseError) return responseError
  if (provider === 'miao' && game === 'sr' && !response?.avatars) {
    return failure('empty', 300)
  }

  const ttl = Number(adapter.cdTime(provider !== 'miao' && response !== payload
    ? { ...response, ttl: response.ttl ?? payload.ttl }
    : response))
  const avatars = new Map()
  const header = {}
  const player = {
    uid, game, isSr: game === 'sr', _update: [],
    setBasicData(data) {
      for (const key of publicHeaderFields) {
        const value = data?.[key]
        if ((typeof value === 'string' && value.trim()) ||
            (typeof value === 'number' && Number.isFinite(value) && value > 0)) {
          header[key] = value
        }
      }
    },
    getAvatar(id) {
      id = String(id)
      if (!avatars.has(id)) avatars.set(id, new Avatar({ id }, game))
      return avatars.get(id)
    }
  }
  adapter.updatePlayer(player, response)
  const result = {}
  for (const id of player._update) {
    const avatar = avatars.get(String(id))
    if (avatar?.game === game && avatar.hasData) result[id] = avatar.toJSON()
  }
  if (!Object.keys(result).length) return failure('empty', 300)
  return { avatars: result, ttl: Number.isFinite(ttl) && ttl > 0 ? ttl : 60, header }
}
