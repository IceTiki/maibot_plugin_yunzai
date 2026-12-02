import GachaData from './GachaData.js'
import GachaPool from './GachaPool.js'
import {detailCfg, statCfg} from './config.mjs'
import {Character} from '../runtime/models/index.js'

export function gachaView(input) {
  if (input.viewData) return input.viewData
  return prepare(input)[0]
}

export function prepare(input) {
  const {mode, game, uid, pool, poolName, records} = input
  const elem = game === 'sr' ? 'sr' : 'hydro'
  if (mode === 'pool') return [{game, elem, pools: input.pools}]
  const stat = mode === 'gachaStat'
  const gacha = stat ? GachaData.stat(records, pool, game) : GachaData.analyse(records, pool, game)
  if (!gacha) throw Error('该卡池暂无记录')
  const player = input.player || {}
  const defaultFace = game === 'gs' ? 10000014 : 1005
  let imgs = Character.get(player.face || defaultFace, game)?.imgs
  if (!imgs?.face) imgs = Character.get(game === 'gs' ? 10000079 : 1005, game).imgs
  const face = {banner: imgs.banner, face: imgs.face, qFace: imgs.qFace,
    name: player.name || '旅行者', sign: player.sign, level: player.level}
  const base = {uid, game, elem, face, poolName,
    type: [302, 12, 22].includes(pool) ? 'weapon' : pool}
  if (stat && statCfg.maxVersion > 0 && gacha.versionData?.length > statCfg.maxVersion) {
    const list = gacha.versionData
    const size = statCfg.maxVersion
    if (input.all) {
      const total = Math.ceil(list.length / size)
      return Array.from({length: total}, (_,i) => ({...base,
        gacha:{...gacha,versionData:list.slice(i*size,(i+1)*size)},
        pageInfo:{page:i+1,total,from:i*size+1,to:Math.min((i+1)*size,list.length),count:list.length}}))
    }
    gacha.hiddenNum = list.length - size
    gacha.shownNum = size
    gacha.versionData = list.slice(0, size)
  } else if (!stat) {
    if (input.all) {
      const pages = GachaData.pageLog(gacha,detailCfg.maxLog)
      if (pages.length > 1) return pages.map(({fiveLog,from,to,count},i) => ({...base,
        gacha:{...gacha,fiveLog},pageInfo:{page:i+1,total:pages.length,from,to,count}}))
    } else GachaData.limitLog(gacha, detailCfg.maxLog)
  }
  return [{...base,gacha}]
}

export function findPool(game, command) {
  const parsed = GachaPool.parse('#' + (game === 'sr' ? '星铁' : '') + command)
  if (parsed) return {game, pools: GachaPool.getData(game, parsed.version, parsed.half)}
  const [item, detail] = command.split('卡池')
  return GachaPool.searchByItem(item, !detail, game === 'sr')
}
