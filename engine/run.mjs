import fs from 'node:fs'
import {Console} from 'node:console'
import {Cfg, Common, Format} from './runtime/components/index.js'

// Upstream numerical rules use logger; stdout is reserved for the JSON result.
globalThis.logger = new Console({stdout:process.stderr, stderr:process.stderr})

for (const game of ['gs', 'sr']) {
  for (const kind of ['artifact', 'character', 'material', 'weapon']) {
    await import('./runtime/resources/meta-' + game + '/' + kind + '/index.js')
  }
}
const { Avatar, Character, Material, Weapon } = await import('./runtime/models/index.js')
const {matchCharacter} = await import('./character-match.mjs')
const enka = (await import('./runtime/models/serv/api/EnkaData.js')).default
const hsr = (await import('./runtime/models/serv/api/EnkaHSRApi.js')).default

const growHelp = [
  '养成计算格式',
  '#养成计算 刻晴：等级90、天赋10/10/10',
  '#养成计算 刻晴 天赋 10 9 10（仅计算天赋）',
  '#养成计算 刻晴 等级89 天赋 10 9 10',
  '#养成计算 雾切 80（从1级升至80级，未突破）',
  '#养成计算 雾切 50-80+（从50级升至80级并突破）'
].join('\n')

// The original falls back to a fresh character if the local panel exceeds any requested target.
function isOverGrowthTarget(local, opt) {
  const all = !opt.level && !opt.talent
  const level = opt.level || (all && {level: 90, promote: 6})
  const talent = opt.talent || (all ? {a: 10, e: 10, q: 10} : {})
  return (level && (local.level > level.level || (local.level === level.level && local.promote > level.promote)))
    || ['a', 'e', 'q'].some(key => local[key] > talent[key])
}

async function profileGrow({text, uid, avatars, aliases}) {
  const {default: grow} = await import('./runtime/growth.js')
  const parseLevel = ({num, plus}) => grow.parseMsg(`测试 等级${num}${plus ? '+' : ''}`).level
  const opt = grow.parseMsg(text.replace(/[：:、]\s*(?=等级|天赋)/g, ' '))
  if (!opt) return growHelp
  const char = matchCharacter(opt.name, 'gs', aliases)
  if (char && !char.isSr) {
    if (char.isCustom) return '自定义角色暂不支持养成计算'
    if (char.isTraveler) return '旅行者暂不支持养成计算'
    let {nums} = opt
    if (!opt.level && nums.length) {
      opt.level = parseLevel(nums[0])
      nums = nums.slice(1)
    }
    if (!opt.talent && nums.length) {
      const [a, e = a, q = e] = nums.map(item => item.num)
      opt.talent = {a, e, q}
      nums = nums.slice(3)
    }
    if (nums.length || !grow.checkChar(opt)) return growHelp + '\n角色等级最高90，天赋最高10'

    let current = {level: 1, promote: 0, a: 1, e: 1, q: 1}
    let localUid = ''
    const notice = []
    if (opt.from) {
      Object.assign(current, opt.from)
      notice.push('已指定起始等级，不读取本地角色数据，天赋从1级开始计算')
    } else {
      const row = avatars?.[char.id]
      const avatar = row && new Avatar(row, 'gs')
      if (!avatar?.hasData) {
        notice.push(`未找到本地${char.name}数据，按1级、天赋1/1/1计算，可先【#更新面板】`)
      } else {
        const local = {...current, level: Number(avatar.level) || 1, promote: Number(avatar.promote) || 0,
          ...avatar.originalTalent}
        if (isOverGrowthTarget(local, opt)) {
          notice.push(`本地${char.name}练度已超过目标，按1级、天赋1/1/1计算`)
        } else {
          current = local
          localUid = uid
        }
      }
    }
    const data = grow.calcChar(char, current, opt)
    return data ? {...data, itemId: Number(char.id), uid: localUid, title: char.name, star: char.star, img: char.face, elem: char.elem, notice}
      : `暂无${char.name}的养成材料数据`
  }

  const weapon = Weapon.get(opt.name, 'gs')
  if (!weapon) return null
  const first = opt.nums[0]
  const target = opt.level || (first && parseLevel(first))
    || {level: weapon.maxLv, promote: weapon.maxPromote}
  const from = opt.from || {level: 1, promote: 0}
  if (opt.talent || opt.nums.length > (opt.level ? 0 : 1)
    || [from, target].some(item => item.level < 1 || item.level > weapon.maxLv || item.promote > weapon.maxPromote)) {
    return growHelp + `\n${weapon.name}最高${weapon.maxLv}级`
  }
  const data = grow.calcWeapon(weapon, from, target)
  if (!data) return `暂无${weapon.name}的养成材料数据`
  const notice = opt.from ? [] : [`默认从1级开始计算，可指定起始等级，如 #养成计算 ${weapon.abbr || weapon.name} 50-80`]
  return {...data, itemId: Number(weapon.id), title: weapon.name, star: weapon.star, img: weapon.icon, isWeapon: true, notice}
}

function growthInventory(consume) {
  const localItems = {
    '智识之冕': {file: 'crown', star: 5, order: 8},
    '大英雄的经验': {file: 'exp-char', star: 4, order: 9},
    '精锻用魔矿': {file: 'exp-weapon', star: 3, order: 9},
    '摩拉': {file: 'mora', star: 3, order: 10}
  }
  const order = {gem: 1, weapon: 1, boss: 2, monster: 2, specialty: 3, normal: 4, talent: 5, weekly: 6}
  const items = consume.filter(row => row.lack_num > 0).map(row => {
    const local = Object.hasOwn(localItems, row.name) ? localItems[row.name] : null
    const material = local ? null : Material.get(row.name, 'gs')
    const star = material?.star || local?.star || row.level || 1
    return {
      label: row.name.replace(/^「(.+)」的(.+)$/, '$1·$2'),
      star,
      icon: material?.icon || (local ? `wiki/imgs/grow/${local.file}.webp` : ''),
      fallbackIcon: row.icon || '',
      num: Format.comma(row.lack_num),
      sort: (local?.order || order[material?.type] || 7) * 10 + (material ? star : 0)
    }
  })
  const mora = Format.comma(consume.find(row => row.name === '摩拉')?.lack_num || 0)
  return {items: items.sort((a, b) => a.sort - b.sort), mora}
}

async function handle(input) {
  const { game = 'gs', operation, name } = input
  if (operation === 'calendarData') {
    const filename = {gs:'Calendar',sr:'CalendarSr',zzz:'CalendarZZZ'}[game]
    if (!filename) throw Error('未知日历')
    const {default: calendar} = await import('./calendar/'+filename+'.mjs')
    return calendar.get(input.payload)
  }
  if (operation === 'gachaPages') return (await import('./gacha/view.mjs')).prepare(input)
  if (operation === 'recordLog') {
    const {RecordLog} = await import('./gacha/record-log.mjs')
    const history = new RecordLog(input)
    return input.allPools ? history.getAll() : history.getPool(input.pool, input.poolName)
  }
  if (operation === 'recordCount') {
    const {RecordCount} = await import('./gacha/record-count.mjs')
    return new RecordCount(input).analyseHistory()
  }
  if (operation === 'cardIndex') {
    const {Meta} = await import('./runtime/components/index.js')
    const index = {}
    for (const game of ['gs','sr']) {
      const meta = Meta.create(game,'char')
      const chars = {}, aliases = {}
      for (const id of meta.getIds()) {
        const char = Character.get(id,game)
        if (!char) continue
        chars[id] = {name:char.name, types:[0,1,2,3].filter(type => char.checkWifeType(type))}
      }
      for (const alias of [...meta.getAlias(), ...Object.keys(meta.alias2)]) {
        const id = meta.getId(alias)
        if (id && chars[id] && alias && !/^\d+$/.test(alias)) aliases[alias] = String(id)
      }
      index[game] = {aliases,chars}
    }
    return index
  }
  if (operation === 'rankRows') {
    return (await import('./rank-view.mjs')).rankRows(input)
  }
  if (operation === 'pools') {
    const {poolDetail} = await import('./runtime/resources/meta-gs/info/pool.js')
    const {poolDetailSr} = await import('./runtime/resources/meta-sr/info/index.js')
    return game === 'sr' ? poolDetailSr : poolDetail
  }
  if (operation === 'findPool') {
    const {findPool} = await import('./gacha/view.mjs')
    return findPool(game, input.command)
  }
  if (operation === 'grow') return profileGrow(input)
  if (operation === 'growInventory') return growthInventory(input.consume)
  if (operation === 'lookup') {
    const char = matchCharacter(name, game, input.aliases)
    if (!char) return null
    const details = char.detail
    return { id: char.id, name: char.name, game: char.game, elem: char.elem, isRelease: char.isRelease, isCustom: char.isCustom, isTraveler: char.isTraveler,
      star: char.star, title: details.title, desc: details.desc, weapon: char.weapon,
      constellations: Object.fromEntries(Object.entries(details.cons || {}).map(([k, c]) => [k, c.name || c.title || ''])),
      talents: Object.fromEntries(Object.entries(details.talent || {}).map(([k, t]) => [k, t.name])) }
  }
  if (operation === 'items') {
    const result = {}
    for (const id of input.ids) {
      const item = Character.get(id, game) || Weapon.get(id, game)
      if (item) result[id] = {item_id: String(item.id), name: item.name, rank_type: String(item.star),
        item_type: item instanceof Character ? '角色' : (game === 'gs' ? '武器' : '光锥')}
    }
    return result
  }
  if (operation === 'normalizeMys') {
    const adapter = game === 'sr'
      ? (await import('./runtime/models/serv/api/MysPanelHSRApi.js')).default
      : (await import('./runtime/models/serv/api/MysPanelApi.js')).default
    const avatars = new Map()
    const player = {_update: [], getAvatar(id) {
      if (!avatars.has(id)) avatars.set(id, new Avatar({id}, game))
      return avatars.get(id)
    }}
    const response = await adapter.response(input.payload, {err() {throw Error('暂无角色数据')}})
    adapter.updatePlayer(player, response)
    return Object.fromEntries([...new Set(player._update)].map(id => [String(id), avatars.get(id).toJSON()]))
  }
  if (operation === 'normalizeShowcase') {
    const { normalizeShowcase } = await import('./showcase.mjs')
    return normalizeShowcase(input)
  }
  if (operation === 'normalize') {
    const avatars = {}
    const updateTime = Date.now()
    const player = {
      _update: [],
      setBasicData() {},
      getAvatar(id) {
        return {setAvatar(data, source) { avatars[id] = {id, name: Character.get(id, game)?.name, ...data, _source: source || 'enka', _time: updateTime} }}
      }
    }
    if (game === 'gs') {
      for (const row of input.payload.avatarInfoList || []) enka.setAvatar(player, row)
    } else {
      const result = await hsr.response(input.payload, {err() { throw Error('展柜未开放') }})
      hsr.updatePlayer(player, result)
    }
    return avatars
  }
  if (operation === 'parseChange' || operation === 'change') {
    const {default: change} = await import('./profile-change.mjs')
    if (operation === 'parseChange') {
      const spec = change.matchMsg(input.text, input.aliases)
      if (!spec) return spec
      const char = Character.get(spec.char, spec.game)
      return {...spec, name: char?.name, isRelease: char?.isRelease, isCustom: char?.isCustom, isTraveler: char?.isTraveler}
    }
    const spec = input.spec || change.matchMsg(input.text || '', input.aliases)
    if (!spec?.change) return false
    const {char, change: modifications} = spec
    const profile = change.getProfile(input.uid, char, modifications, spec.game || game, input.snapshots)
    return profile && profile.toJSON()
  }
  if (operation === 'render') {
    const {screenshot} = await import('./render.mjs')
    return screenshot(input, input.avatar ? new Avatar(input.avatar, game) : null)
  }
  if (operation === 'profileListData') {
    const moment = (await import('moment')).default
    const ids = []
    const updateTime = {}
    let latest = 0
    let source = ''
    for (const [id, row] of Object.entries(input.avatars)) {
      if (!Character.get(id, game)) continue
      const profile = new Avatar(row, game)
      if (!profile.isProfile || !profile.hasData) continue
      if (input.requireArtis &&
        (!profile.hasArtis() || !Object.values(profile.getArtisMark().artis).some(Boolean))) continue
      ids.push(id)
      const label = {EnkaHSR: 'Enka.Network', mysPanel: '米游社'}[row._source] || profile.dataSource
      if (!source) source = label
      // Avatar initializes absent timestamps to now, so read the saved fields.
      const stamp = typeof row._time === 'number'
        ? moment(row._time)
        : moment(row._time, moment.ISO_8601, true)
      if (stamp.isValid() && stamp.valueOf() > latest) {
        latest = stamp.valueOf()
        source = label
        updateTime.profile = stamp.utcOffset(8).format('MM-DD HH:mm')
      }
    }
    return {ids, source, updateTime}
  }
  if (operation === 'profileReady') {
    const avatar = new Avatar(input.avatar, game)
    return Boolean(avatar.isProfile && avatar.hasData)
  }
  if (operation === 'panel') {
    const avatar = new Avatar(input.avatar, game)
    if (!avatar.isProfile || !avatar.attr) throw Error('缺少可计算的装备或天赋数据')
    const enemyLv = game === 'sr' ? 80 : input.enemyLv ?? 103
    const damage = await avatar.calcDmg({enemyLv})
    const rank = damage && await avatar.calcDmg({enemyLv,mode:'single'})
    const marks = avatar.getArtisMark(true)
    return {name: avatar.name, level: avatar.level, cons: avatar.cons,
      weapon: avatar.weapon?.name, attr: avatar.attr, mark: marks?.mark,
      rank_damage: rank?.avg, artifacts: marks?.artis, damage: damage?.ret || []}
  }
  throw Error('未知计算任务')
}

try {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'))
  const defaultCfg = Common.cfg
  Common.cfg = (key, ...args) => key === 'teamCalc' ? input.teamCalc === true : defaultCfg(key, ...args)
  const get = Cfg.get
  Cfg.get = (key, fallback) => {
    if (key === 'qFace') return input.qFace !== false
    if (key === 'commaGroup') {
      const group = input.commaGroup
      return Number.isInteger(group) && group >= 1 && group <= 999 ? group : 3
    }
    return get(key, fallback)
  }
  const result = await handle(input)
  await new Promise((resolve, reject) => process.stdout.write(JSON.stringify({result}) + '\n', error => error ? reject(error) : resolve()))
  process.exit(0)
} catch (error) {
  console.error(error.stack)
  process.exit(1)
}
