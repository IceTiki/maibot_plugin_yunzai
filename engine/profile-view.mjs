// View data adapted from miao-plugin, pinned revision in build.py (MIT).
import lodash from 'lodash'
import {Format, Meta} from './runtime/components/index.js'
import {Artifact} from './runtime/models/index.js'
import ArtisMarkCfg from './runtime/models/artis/ArtisMarkCfg.js'

export async function profileView(profile, uid, mode, params) {
    profile.uid = uid
    const char = profile.char
    if (mode === 'artis') {
      const game = char.game
      return {uid, game, elem: char.elem, imgs: profile.imgs,
        data: profile, costume: profile.costume ? '2' : '', artisDetail: profile.getArtisMark(),
        artisKeyTitle: Artifact.getArtisKeyTitle(game), attrMap: Meta.getMeta(game, 'arti').attrMap,
        charCfg: ArtisMarkCfg.getCfg(profile)}
    }
    let a = profile.attr
    let base = profile.base
    let attr = {}
    let game = char.game
    let isGs = game === 'gs'
    let isSr = !isGs

    lodash.forEach((isGs ? 'hp,def,atk,mastery' : 'hp,def,atk,speed').split(','), (key) => {
      let fn = (n) => Format.comma(n, key === 'hp' ? 0 : 1)
      attr[key] = fn(a[key])
      attr[`${key}Base`] = fn(base[key])
      attr[`${key}Plus`] = fn(a[key] - base[key])
    })
    lodash.forEach((isGs ? 'cpct,cdmg,recharge,dmg' : 'cpct,cdmg,recharge,dmg,effPct,effDef,heal,stance,joy').split(','), (key) => {
      let fn = Format.pct
      let key2 = key
      if (key === 'dmg') {
        if (isGs) {
          if (a.phy > a.dmg) {
            key2 = 'phy'
          }
        }
      }
      attr[key] = fn(a[key2])
      attr[`${key}Base`] = fn(base[key2])
      attr[`${key}Plus`] = fn(a[key2] - base[key2])
    })

    const {enemyLv = isGs ? 103 : 80, ...damageOptions} = params
    const dmgCalc = await getProfileDmgCalc({profile, enemyLv, mode, params: damageOptions})
    let artisDetail = profile.getArtisMark()
    // 处理一下allAttr，确保都有9个内容，以获得比较好展示效果
    let allAttr = profile.artis.getAllAttr() || []
    allAttr = lodash.slice(allAttr, 0, 9)
    for (let idx = allAttr.length; idx < 9; idx++) {
      allAttr[idx] = {}
    }
    artisDetail.allAttr = allAttr

    let artisKeyTitle = Artifact.getArtisKeyTitle(game)
    let data = profile.getData('name,abbr,cons,level,talent,dataSource,updateTime,imgs')
    if (isSr) {
      let treeData = []
      let treeMap = {}
      // 属性
      lodash.forEach('0113355778'.split(''), (pos, idx) => {
        treeData[pos] = treeData[pos] || []
        let tmp = { type: 'tree', img: '/meta-sr/public/icons/tree-cpct.webp' }
        treeData[pos].push(tmp)
        treeMap[idx + 201 + ''] = tmp
      })
      // 属性建成后图标替换
      lodash.forEach(Object.keys(char.detail.tree), (id) => {
        let ret = /([12][01][0-9])$/.exec(id + '')
        if (ret && ret[1]) {
          let treeId = ret[1]
          if (treeId[0] === '2') {
            treeMap[treeId].img = `/meta-sr/public/icons/tree-${char.detail?.tree?.[id]?.key}.webp`
          }
        }
      })
      // 能力
      lodash.forEach([2, 4, 6], (pos, idx) => {
        let tmp = { type: 'talent', img: data.imgs[`tree${idx + 1}`] }
        treeData[pos] = tmp
        treeMap[idx + 101 + ''] = tmp
      })
      // 点亮图标
      lodash.forEach(profile.trees, (id) => {
        let ret = /([12][01][0-9])$/.exec(id + '')
        if (ret && ret[1]) {
          let treeId = ret[1]
          if (treeMap?.[treeId]) {
            treeMap[treeId].value = 1
          }
        }
      })
      data.treeData = treeData
    }
    data.weapon = profile.getWeaponDetail()
    return {
      save_id: uid,
      uid,
      game,
      data,
      attr,
      elem: char.elem,
      hsr_paths: char.weapon,
      dmgCalc,
      artisDetail,
      artisKeyTitle,
      bodyClass: `char-${char.name}`,
      mode,
      wCfg: {},
      changeProfile: false
    }
}

async function getProfileDmgCalc ({ profile, enemyLv, mode, params }) {
    let dmgMsg = []
    let dmgData = []
    let dmgCalc = await profile.calcDmg({
      enemyLv,
      mode,
      ...params
    })
    if (dmgCalc && dmgCalc.ret) {
      lodash.forEach(dmgCalc.ret, (ds) => {
        if (ds.type !== 'text') {
          ds.dmg = Format.comma(ds.dmg, 0)
          ds.avg = Format.comma(ds.avg, 0)
        }
        dmgData.push(ds)
      })
      lodash.forEach(dmgCalc.msg, (msg) => {
        msg = msg.replace(':', '：')
        dmgMsg.push(msg.split('：'))
      })

      dmgCalc.dmgMsg = dmgMsg
      dmgCalc.dmgData = dmgData
    }

    if (mode === 'dmg' && dmgCalc?.dmgCfg?.basicRet) {
      const {dmgCfg} = dmgCalc
      const basic = dmgCfg.basicRet
      // The upstream model uses a truthiness check for index zero. Match the
      // heading to the same filtered, one-based rows shown in the damage list.
      const matchingIndex = dmgData.findIndex(row => row.title === basic.title)
      if (params.idxIsInput) {
        dmgCfg.userIdx = Math.max(params.dmgIdx - 1, 0)
      } else if (dmgData[dmgCfg.userIdx]?.title !== basic.title && matchingIndex >= 0) {
        dmgCfg.userIdx = matchingIndex
      }
      lodash.forEach(dmgCalc.dmgRet, (row) => {
        lodash.forEach(row, (ds) => {
          ds.val = (ds.avg > basic.avg ? '+' : '') + Format.comma(ds.avg - basic.avg)
          ds.dmg = Format.comma(ds.dmg, 0)
          ds.avg = Format.comma(ds.avg, 0)
        })
      })
      basic.dmg = Format.comma(basic.dmg)
      basic.avg = Format.comma(basic.avg)
    }

    return dmgCalc
  }
