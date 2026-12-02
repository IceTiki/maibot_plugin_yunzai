// Adapted from genshin 0290a17 model/logCount.js. SQLite supplies ascending pull IDs.
import fs from 'node:fs'
import moment from 'moment'
import lodash from 'lodash'
import {Character, Weapon} from '../runtime/models/index.js'

const pools = JSON.parse(fs.readFileSync(new URL('./count-pools.json', import.meta.url)))
function icon(name, type, game) {
  if (type === '角色' || type === 'role') return Character.get(name, game)?.imgs?.face || ''
  return Weapon.get(name, game)?.imgs?.icon || ''
}

export class RecordCount {
  constructor({uid, game, pool, poolName, records, isGroup}) {
    this.e = {game, isGroup}
    this.type = pool
    this.typeName = poolName
    this.uid = uid
    this.rows = records.filter(row => Number(row.uigf_gacha_type) === pool)
    /** 五星角色 */
    this.role5 = ["刻晴", "莫娜", "七七", "迪卢克", "琴", "提纳里", "迪希雅"]
    /** 五星武器 */
    this.weapon5 = [
      "阿莫斯之弓",
      "天空之翼",
      "天空之卷",
      "天空之脊",
      "天空之傲",
      "天空之刃",
      "四风原典",
      "和璞鸢",
      "狼的末路",
      "风鹰剑",
    ]
    if (game === "sr") {
      /** 五星角色 */
      this.role5 = ["姬子", "杰帕德", "彦卿", "白露", "瓦尔特", "克拉拉", "布洛妮娅"]
      /** 五星武器 */
      this.weapon5 = [
        "银河铁道之夜",
        "无可取代的东西",
        "但战斗还未结束",
        "以世界之名",
        "制胜的瞬间",
        "如泥酣眠",
        "时节不居",
      ]
    }
  }

  analyseHistory() {
    let all = this.rows
    let game = this.e?.game


    let poolCfg = [...(pools[this.type] || [])].reverse().map(v => ({
      ...v, start: moment(v.from).unix(), end: v.to ? moment(v.to).unix() : Infinity,
    }))

    let sortName
    if (this.type == 301) {
      sortName = pools.role
    } else {
      sortName = pools.weapon
    }

    let pool = {}
    let fiveNum = 0
    let fourNum = 0

    for (let row of all) {
      // 判断属于卡池
      let time = moment(row.time).unix()

      /* eslint-disable no-labels */
      b: for (let i in poolCfg) {
        if (time >= poolCfg[i].start && time <= poolCfg[i].end) {
          if (!pool[poolCfg[i].start]) {
            pool[poolCfg[i].start] = {
              count: 1,
              list: [],
              name: poolCfg[i].name,
              five: poolCfg[i].five,
              start: moment(poolCfg[i].from, "YYYY-MM-DD HH:mm:ss").format("YYYY-MM-DD"),
              end: poolCfg[i].to ? moment(poolCfg[i].to, "YYYY-MM-DD HH:mm:ss").format("YYYY-MM-DD") : "进行中",
            }
          } else {
            pool[poolCfg[i].start].count++
          }
          if (row.rank_type == 5) {
            if (row.name != "未知") {
              pool[poolCfg[i].start].list.push({
                name: row.name,
                icon: icon(row.name, row.item_type, game),
                rank_type: row.rank_type,
                item_type: row.item_type,
                time,
                num: fiveNum + 1,
              })
            }
            fiveNum = 0
            fourNum++
          } else if (row.rank_type == 4) {
            pool[poolCfg[i].start].list.push({
              name: row.name,
              icon: icon(row.name, row.item_type, game),
              rank_type: row.rank_type,
              item_type: row.item_type,
              time,
              num: fourNum + 1,
            })
            fourNum = 0
            fiveNum++
          } else {
            fiveNum++
            fourNum++
          }
          break b
        } else {
          delete poolCfg[i]
        }
      }
    }

    let tmp = []
    for (let i in pool) {
      tmp.push(pool[i])
    }
    pool = tmp.reverse()

    if (pool.length <= 0) {
      return false
    }

    let line = 0
    let res = []
    for (let i in pool) {
      line++
      pool[i].role = {}

      pool[i].five = pool[i].five.map(v => sortName[v] ?? v).join("、")
      for (let val of pool[i].list) {
        if (!pool[i].role[val.name]) {
          pool[i].role[val.name] = {
            name: val.name,
            icon: icon(val.name, val.item_type, game),
            rank_type: val.rank_type,
            item_type: val.item_type,
            count: 1,
          }
        } else {
          pool[i].role[val.name].count++
        }
      }
      delete pool[i].list

      // 排序
      for (let j in pool[i].role) {
        let sort = (pool[i].role[j].rank_type - 3) * 1000 + pool[i].role[j].count
        if (this.role5.includes(pool[i].role[j].name)) {
          sort--
        }
        if (this.weapon5.includes(pool[i].role[j].name)) {
          sort--
        }
        if (pool[i].role[j].item_type == "角色" && pool[i].role[j].rank_type == 5) {
          sort += 1000
        }
        pool[i].role[j].sort = sort
      }

      pool[i].roleNum = Object.keys(pool[i].role).length
      pool[i].role = lodash.orderBy(pool[i].role, ["sort"], ["desc"])

      res.push(pool[i])
      line += Math.ceil(pool[i].roleNum / 6)

      if (this.e.isGroup && line >= 12) {
        break
      }
    }

    // if (line - pool.length <= 0) {
    //   return false;
    // }

    return {
      saveId: this.uid,
      uid: this.uid,
      pool: res,
      typeName: this.typeName,
      isGroup: this.e.isGroup,
    }
  }
}
