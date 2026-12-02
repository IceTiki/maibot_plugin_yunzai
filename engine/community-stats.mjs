// Adapted from Miao 01c3e7a stat/AbyssStat, HutaoApi and AbyssTeam.
import lodash from 'lodash'
import fs from 'node:fs'
import path from 'node:path'
import Format from './runtime/components/Format.js'
import {ArtifactSet, Avatar, Character, Weapon} from './runtime/models/index.js'

export function ownership({cmd: msg, avg, abyss}) {
  const own = new Map((abyss.has_list || []).map(row => [Character.get(row.name)?.id, row.own_rate]))
  const consData = {data: {}, totalCount: 0, lastUpdate: avg.last_update}
  for (const row of Object.values(avg.result)) {
    const id = Character.get(row.role)?.id
    if (!id) continue
    consData.totalCount = Math.max(consData.totalCount, Number(row.role_sum) || 0)
    consData.data[id] = {avatar: Number(id), holdingRate: own.get(id) ? own.get(id)/100 : null,
      rate: Array.from({length:7}, (_,i) => ({id:i,value:(row['c'+i] || 0)/100}))}
  }
  let mode = /持有/.test(msg) ? 'char' : 'cons'

  let conNum = -1
  if (mode === 'cons') {
    lodash.forEach([/0|零/, /1|一/, /2|二/, /3|三/, /4|四/, /5|五/, /6|六|满/], (reg, idx) => {
      if (reg.test(msg)) {
        conNum = idx
        return false
      }
    })
  }

  let data = consData.data

  let ret = []

  lodash.forEach(data, (ds) => {
    let char = Character.get(ds.avatar)
    if (!char) return
    if ([ 10000005, 10000007, 20000000 ].includes(ds.avatar)) return

    let data = {
      name: char.name || ds.avatar,
      abbr: char.abbr,
      star: char.star || 3,
      side: fs.existsSync(path.join(process.env.YUNZAI_MIAO_RESOURCES,char.side)) ? char.side : char.face,
      hold: ds.holdingRate
    }

    if (mode === 'char') {
      data.cons = lodash.map(ds.rate, (c) => {
        c.value = c.value * (ds.holdingRate || 0)
        return c
      })
    } else {
      data.cons = ds.rate
    }
    data.cons = lodash.sortBy(data.cons, ['id'])

    ret.push(data)
  })

  if (conNum > -1) {
    ret = lodash.sortBy(ret, [`cons[${conNum}].value`])
    ret.reverse()
  } else {
    ret = lodash.sortBy(ret, [ (d) => d.hold === null ? -1 : d.hold ])
  }
  // 渲染图像
  return {
    chars: ret,
    mode,
    conNum,
    totalCount: consData.totalCount || 0,
    lastUpdate: consData.lastUpdate,
    pct: function (num) {
      return (num * 100).toFixed(2)
    }
  }
}

export function usage({cmd: msg, abyss: abyssData}) {
  const isHard = /幽境|危战/.test(msg)
  const modeName = '使用率'
  const abyssName = isHard ? '幽境危战' : '深渊'
  let ret = []
  let chooseFloor = -1


  let floorName = {}
  if (isHard) {
    floorName = { 12: "5&6层" }
  } else {
    floorName = { 12: "十二层" }
  }

  lodash.forEach(floorName, (cn, num) => {
    let reg = new RegExp(`${cn}|${num}`)
    if (reg.test(msg)) {
      chooseFloor = num
      return false
    }
  })

  let ranks = []
  if (Array.isArray(abyssData.result?.[0])) {
    const rankOrder = { "S+": 0, "S": 1, "A": 2, "B": 3, "C": 4 };
    const allowedRanks = ["S+", "S", "A", "B", "C"];
    let rankGroups = abyssData.result[0].filter(group => allowedRanks.includes(group.rank_name));

    rankGroups.forEach((group) => {
      let avatars = []
      if (group.list) {
        group.list.forEach((charData) => {
          let name = charData.name ? charData.name.trim() : "";
          let char = Character.get(name);
          if (char && charData.use_rate > 0) {
            avatars.push({
              name: char.name,
              star: char.star,
              value: charData.use_rate / 100,
              face: char.face
            });
          }
        });
      }
      ranks.push({
        rank_name: group.rank_name,
        rank_class: group.rank_class,
        avatars: lodash.sortBy(avatars, "value").reverse()
      });
    });
    ranks = lodash.sortBy(ranks, (item) => rankOrder[item.rank_name]);
  }

  if (chooseFloor === -1 || chooseFloor === 12 || chooseFloor === "12") {
    ret.push({
      floor: 12,
      ranks
    })
  }

  return {
    abyss: ret,
    floorName,
    chooseFloor,
    mode: "use",
    modeName,
    abyssName,
    totalCount: abyssData.top_own || 0,
    lastUpdate: abyssData.last_update
  }
}

function floorTeams(abyssData) {
    let urlMap = {}
    lodash.forEach(abyssData.has_list, (ds) => {
      let char = Character.get(ds.name)
      if (char) urlMap[ds.avatar] = char.id
    })

    let teamList = null
    if (lodash.isArray(abyssData.result)) {
      for (let list of abyssData.result) {
        if (lodash.isArray(list) && list.length > 0 && list[0].role && lodash.isArray(list[0].role)) {
          teamList = list
          break
        }
      }
    }

    if (!teamList) return []

    let floorData = { floor: 12, up: [], down: [] }
    lodash.forEach(teamList, (ds) => {
      let teamIds = []
      lodash.forEach(ds.role, (role) => {
        if (urlMap[role.avatar]) teamIds.push(urlMap[role.avatar])
      })

      if (teamIds.length > 0) {
        let item = teamIds.join(",")
        if (ds.up_use_num > 0) floorData.up.push({ item, rate: ds.up_use_num })
        if (ds.down_use_num > 0) floorData.down.push({ item, rate: ds.down_use_num })
      }
    })

    return [floorData]
}

export function teams({avatars, abyss}) {
  const abyssData = floorTeams(abyss)
  const avatarData = Object.values(avatars).filter(row => Character.get(row.id, "gs")).map(row => new Avatar(row, "gs"))
  let avatarRet = {}
  let data = {}
  let noAvatar = {}
  lodash.forEach(avatarData, (avatar) => {
    let t = avatar.originalTalent || {}
    avatarRet[avatar.id] = Math.min(avatar.level, (avatar.weapon?.level || 1)) * 100 + Math.max(t?.a || 1, t?.e || 1, t?.q || 1) * 1000
  })

  let getTeamCfg = (str) => {
    let teams = str.split(',')
    teams.sort()
    let teamMark = 0
    lodash.forEach(teams, (a) => {
      if (!avatarRet[a]) {
        teamMark = -1
        noAvatar[a] = true
      }
      if (teamMark !== -1) {
        teamMark += avatarRet[a] * 1
      }
    })
    if (teamMark === -1) {
      teamMark = 1
    }
    return {
      key: teams.join(','),
      mark: teamMark
    }
  }

  let hasSame = function (team1, team2) {
    for (let idx = 0; idx < team1.length; idx++) {
      if (team2.includes(team1[idx])) {
        return true
      }
    }
    return false
  }

  lodash.forEach(abyssData, (ds) => {
    let floor = ds.floor
    if (!data[floor]) {
      data[floor] = {
        up: {},
        down: {},
        teams: []
      }
    }
    lodash.forEach(['up', 'down'], (halfKey) => {
      lodash.forEach(ds[halfKey], (ds) => {
        let teamCfg = getTeamCfg(ds.item)
        if (teamCfg) {
          if (!data[floor][halfKey][teamCfg.key]) {
            data[floor][halfKey][teamCfg.key] = {
              count: 0,
              mark: 0,
              hasTeam: teamCfg.mark > 1
            }
          }
          data[floor][halfKey][teamCfg.key].count += ds.rate
          data[floor][halfKey][teamCfg.key].mark += ds.rate * teamCfg.mark
        }
      })
    })

    let temp = []
    lodash.forEach(['up', 'down'], (halfKey) => {
      lodash.forEach(data[floor][halfKey], (ds, team) => {
        temp.push({
          team,
          teamArr: team.split(','),
          half: halfKey,
          count: ds.count,
          mark: ds.mark,
          mark2: 1,
          hasTeam: ds.hasTeam
        })
      })
      temp = lodash.sortBy(temp, 'mark')
      data[floor].teams = temp.reverse()
    })
  })

  let ret = {}

  lodash.forEach(data, (floorData, floor) => {
    ret[floor] = {}
    let ds = ret[floor]
    lodash.forEach(floorData.teams, (t1) => {
      if (t1.mark2 <= 0) {
        return true
      }
      lodash.forEach(floorData.teams, (t2) => {
        if (t1.mark2 <= 0) {
          return true
        }
        if (t1.half === t2.half || t2.mark2 <= 0) {
          return true
        }

        let teamKey = t1.half === 'up' ? (t1.team + '+' + t2.team) : (t2.team + '+' + t1.team)
        if (ds[teamKey]) {
          return true
        }
        if (hasSame(t1.teamArr, t2.teamArr)) {
          return true
        }

        ds[teamKey] = {
          up: t1.half === 'up' ? t1 : t2,
          down: t1.half === 'up' ? t2 : t1,
          count: Math.min(t1.count, t2.count),
          mark: t1.hasTeam && t2.hasTeam ? t1.mark + t2.mark : t1.count + t2.count // 如果不存在组队则进行评分惩罚
        }
        t1.mark2--
        t2.mark2--
        return false
      })
      if (lodash.keys(ds).length >= 20) {
        return false
      }
    })
  })

  lodash.forEach(ret, (ds, floor) => {
    ds = lodash.sortBy(lodash.values(ds), 'mark')
    ds = ds.reverse()
    ds = ds.slice(0, 4)

    lodash.forEach(ds, (team) => {
      team.up.teamArr = Character.sortIds(team.up.teamArr)
      team.down.teamArr = Character.sortIds(team.down.teamArr)
    })

    ret[floor] = ds
  })

  let avatarMap = {}

  lodash.forEach(avatarData, (ds) => {
    let char = Character.get(ds.id)
    avatarMap[ds.id] = {
      id: ds.id,
      name: ds.name,
      star: ds.star,
      level: ds.level,
      cons: ds.cons,
      face: char.face
    }
  })

  lodash.forEach(noAvatar, (d, id) => {
    let char = Character.get(id)
    avatarMap[id] = {
      id,
      name: char.name,
      face: char.face,
      star: char.star,
      level: 0,
      cons: 0
    }
  })

  return {
    teams: ret,
    avatars: avatarMap
  }
}

// Weapon and artifact usage formatting follows the pinned MIT CharWikiData.
const usageLists = {
getWeaponsData (data = []) {
    let weapons = []

    lodash.forEach(data, (ds) => {
      const weapon = Weapon.get(ds.name)
      if (!weapon) return
      weapons.push({
        ...weapon.getData('name,abbr,img,star'),
        value: ds.rate / 100
      })
    })

    weapons = lodash.sortBy(weapons, 'value')
    weapons = weapons.reverse()
    lodash.forEach(weapons, (ds) => {
      ds.value = Format.percent(ds.value, 1)
    })
    return weapons
  },

  /**
   * 圣遗物使用
   * @param data
   * @returns {*[]}
   */
  getArtisData (data = []) {
    let artis = []

    lodash.forEach(data, (ds) => {
      let imgs = []
      let abbrs = []
      let sets = ds.name.split("+")
      
      lodash.forEach(sets, (t) => {
        let ret = /(.*?)(4|2)$/.exec(t)
        if (ret) {
          let name = ret[1]
          let count = ret[2]
          let artiSet = ArtifactSet.get(name)
          if (artiSet) {
            imgs.push(artiSet.img)
            abbrs.push(artiSet.abbr + count)
          }
        } else {
           // 处理"暂无套装"等情况
           if (t === "暂无套装") {
	   imgs.push("common/item/artifact-icon.webp")
             abbrs.push("其它")
           }
        }
      })

      if (abbrs.length > 0) {
        artis.push({
          imgs,
          title: abbrs.join("+"),
          value: ds.rate / 100
        })
      }
    })

    artis = lodash.sortBy(artis, 'value')
    artis = artis.reverse()
    artis.forEach((ds) => {
      ds.value = Format.percent(ds.value)
    })
    return artis
  }
}

export function wikiStats({average, ownership}) {
  if (!average) return {holding:false, usage:{}}
  const holding = {
    num:Format.percent((Number(ownership) || 0)/100),
    avgLevel:(Number(average.avg_level) || 0).toFixed(1),
    avgCons:(Number(average.avg_class) || 0).toFixed(2),
    cons:Array.from({length:7}, (_,cons) => ({cons,num:Format.percent((Number(average['c'+cons]) || 0)/100)}))
  }
  return {holding, usage:{weapons:usageLists.getWeaponsData(average.weapon), artis:usageLists.getArtisData(average.artifacts_set)}}
}
