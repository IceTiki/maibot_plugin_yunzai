import lodash from 'lodash'
import MysAvatar from './runtime/models/avatar/MysAvatar.js'
import {Avatar, Artifact, Character, Material, Weapon} from './runtime/models/index.js'

function filterSingleEffArtis (artis) {
  return artis.filter(arti => {
    // 仅过滤主词条非固定圣遗物/遗器
    if (arti.idx != null && arti.idx < 2) return true

    let keys = Object.keys(arti.charWeight || {}).filter(k => arti.charWeight[k] > 0)
    if (keys.length === 0) return true

    let count = 0
    let mainEff = arti.main && keys.includes(arti.main.key)
    if (mainEff) count++
    if (arti.attrs) {
      arti.attrs.forEach(attr => {
        if (keys.includes(attr.key)) count++
      })
    }

    if (mainEff && count === 1) return false
    return true
  })
}

function todayMaterial(profiles, week) {
    let citys = {}
    let count = 0
    // 添加素材方法
    let addMaterial = (name, data, sortFn = (d) => d.id) => {
      let mat = Material.get(name)
      if (!mat || mat.week * 1 !== week) {
        return true
      }
      let { city, cid, type } = mat

      // 如果没有城市数据，则创建
      if (!citys[cid]) {
        citys[cid] = {
          city,
          week: mat.week,
          talent: {},
          weapon: {}
        }
      }
      let curr = citys[cid][type]
      // 如果没有材料信息，则补充
      if (!curr?.material) {
        let mData = mat.getData('name,city,source,icon')
        let tmp = []
        lodash.forEach(mat.items, (n) => {
          let starMat = Material.get(n)
          tmp.push(starMat.icon)
        })
        mData.icons = tmp.reverse()
        curr.material = mData
        curr.data = []
      }

      // 获取排序字段
      let sortArr = sortFn(data)
      let sort = 0
      for (let i = 0; i <= 3; i++) {
        sort += sortArr[i] * 10 ** (6 - 2 * i)
      }
      // 如果已经满，则排序靠后
      if (data.isMax) {
        sort = sort - 10 ** 8
      }
      data.sort = sort

      // done
      curr.data.push(data)
    }

    profiles.forEach((avatar) => {
      count++
      let { char, weapon, talent } = avatar

      // 添加天赋素材
      addMaterial(char?.materials?.talent, {
        ...char.getData('id,name,face,star'),
        ...avatar.getData('level,cons'),
        talent,
        isMax: avatar.isMaxTalent
      }, (d) => [d.level, d.star, d.cons, d.id - 10000000])

      // 添加武器素材
      let wData = weapon && Weapon.get(weapon.name)
      if (!wData) return
      addMaterial(wData?.materials?.weapon, {
        ...wData.getData('id,abbr,icon,star'),
        level: weapon.level,
        affix: weapon.affix,
        face: char.side,
        isMax: weapon.promote >= wData.maxPromote
      }, (d) => [d.level, d.star, d.affix, d.id / 100])
    })

    if (count === 0) {
      return false
    }

    let ret = []
    lodash.forEach(citys, (ds) => {
      ds.talent.data = lodash.orderBy(ds.talent?.data, ['sort']).reverse()
      ds.weapon.data = lodash.orderBy(ds.weapon?.data, ['sort']).reverse()
      ret.unshift(ds)
    })
    return ret
}

export function collectionView({game, uid, avatars, mode, week, star, elements = [], talentDay, theater, index = {}, header = {}, isSelfCookie = false, updateTime = {}, artisNumber = 28}) {
  const profiles = Object.values(avatars).map(row => new Avatar(row, game))
  if (mode === 'today') return {uid, data: todayMaterial(profiles, week % 3 + 1)}
  if (mode === 'artisList') {
    const pieces = profiles.filter(p => p.hasArtis()).flatMap(profile => {
      const marks = profile.getArtisMark()
      return Object.entries(marks.artis).map(([idx, item]) => ({...item, idx, avatar: profile.name,
        side: profile.char.side, charWeight: marks.charWeight}))
    })
    return {uid, game, artis: lodash.sortBy(filterSingleEffArtis(pieces), '_mark').reverse().slice(0, artisNumber),
      artisKeyTitle: Artifact.getArtisKeyTitle(game)}
  }
  const rows = profiles.map(profile => {
    const row = profile.getDetail()
    const keys = game === 'sr' ? ['a','e','q','t'] : ['a','e','q']
    row.aeq = keys.reduce((sum, key) => sum + profile.talent?.[key]?.original, 0) || keys.length
    if (profile.isProfile) {
      row.artisSet = profile.artis.getSetData()
      row.artisMark = lodash.pick(profile.getArtisMark(false), ['mark','markClass','names'])
    }
    if (mode === 'talentStats') row.materials = profile.getMaterials()
    return row
  })
  let ordered = lodash.orderBy(rows.filter(row => (!star || row.star === star)
    && (!elements.length || elements.includes(row.elem)) && (!talentDay || talentDay === 7
    || row.materials?.talent?.num === ['周一/周四','周二/周五','周三/周六'][(talentDay - 1) % 3])),
    ['level','star','aeq','cons','weapon.level','weapon.star','weapon.affix','fetter']).reverse()
  if (theater) {
    const candidates = new Map(rows.map(row => [Number(row.id), row]))
    for (const id of theater.initial) {
      const char = Character.get(id, 'gs')
      if (!char || (candidates.get(id)?.level || 0) >= 90) continue
      const talent = Object.fromEntries(['a','e','q'].map(key => [key,{level:8,original:8}]))
      candidates.set(id, {...char.getData('id,name,elem,abbr,star,face'),level:90,cons:0,talent})
    }
    const allowed = [...candidates.values()].filter(row => row.level >= 70
      && ![10000117,10000118].includes(Number(row.id))
      && (theater.elements.includes(row.elem) || theater.invite.includes(Number(row.id))))
    ordered = lodash.orderBy(allowed,['elem','level','star','aeq','cons','weapon.level','weapon.star','weapon.affix','fetter']).reverse()
  }
  const first = profiles[0]
  const player = {
    ...lodash.pick(header, ['name', 'level', 'face', 'sign']),
    forEachAvatar: callback => profiles.forEach(callback),
    setBasicData(data) {
      for (const key of ['name', 'level']) {
        if (data[key]) this[key] = data[key]
      }
    },
    save() {} // This view reads account data without modifying stored builds.
  }
  MysAvatar.setMysInfo(player, index)
  player.info.stats.avatar ??= 0
  const info = MysAvatar.getInfo(player)
  info.statMap = {achievement:'成就', wayPoint:'锚点', avatar:'角色', avatar5:'五星角色', goldCount:'金卡总数'}
  const face = (player.face && Character.get(player.face, game)?.imgs)
    || Character.get(ordered[0]?.id || first.id, game)?.imgs || first.char.imgs
  return {uid, game, week, mode: mode === 'talentStats' ? 'talent' : mode === 'roster' ? 'avatar' : 'stat',
    avatars: ordered, face: {...face, name: player.name || '#' + uid, level: player.level, sign: player.sign},
    updateTime: {profile: Object.values(avatars)[0]?._time ? first.updateTime : '', ...updateTime}, info, isSelfCookie}
}
