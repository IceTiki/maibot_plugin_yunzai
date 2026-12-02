// Read-only calculations adapted from genshin 0290a17 model/gachaLog.js.
import { Character, Weapon } from '../runtime/models/index.js'
import { poolDetail } from '../runtime/resources/meta-gs/info/pool.js'

const allPools = {
  gs: [[301, "角色"], [302, "武器"], [500, "集录"], [200, "常驻"]],
  sr: [[11, "角色"], [21, "角色联动"], [12, "光锥"], [22, "光锥联动"], [500, "集录"], [1, "常驻"]],
}

export class RecordLog {
  constructor({uid, game, records}) {
    this.uid = uid
    this.e = {game, isSr: game === 'sr'}
    this.records = records
  }

  getAll() {
    const logData = allPools[this.e.game]
      .map(([type, typeName]) => this.getPool(type, typeName))
      .filter(pool => pool?.allNum)
    if (!logData.length) return null
    const fiveMaxNum = Math.max(...logData.map(pool => pool.fiveLog.length))
    for (let i of logData) {
      let diffNum = fiveMaxNum - i.fiveLog.length
      if (diffNum > 0) {
        i.fiveLog = i.fiveLog.concat(new Array(diffNum).fill({ isUp: false, isNull: true }))
      }
    }
    const totalNum = logData.reduce((sum, pool) => sum + (Number(pool.allNum) || 0), 0)
    // Cross-pool values are explicitly weighted estimates, never the first pool's values.
    const fiveWeight = logData.reduce((sum, pool) => sum + (Number(pool.fiveNum) || 0), 0)
    const validWeight = logData.reduce((sum, pool) => {
      const fiveNum = Number(pool.fiveNum) || 0
      const wai = Number(pool.wai) || 0
      return sum + Math.max(fiveNum - wai, 0)
    }, 0)
    const noWaiWeight = logData.reduce((sum, pool) => {
      const fiveNum = Number(pool.fiveNum) || 0
      const big = Number(pool.bigNum) || 0
      return sum + Math.max(fiveNum - big, 0)
    }, 0)
    const combinedFiveAvg = fiveWeight
      ? Math.round(
          logData.reduce(
            (sum, pool) => sum + (Number(pool.fiveAvg) || 0) * (Number(pool.fiveNum) || 0),
            0,
          ) / fiveWeight,
        )
      : 0
    const combinedIsvalidNum = validWeight
      ? Math.round(
          logData.reduce(
            (sum, pool) =>
              sum +
              (Number(pool.isvalidNum) || 0) *
                Math.max((Number(pool.fiveNum) || 0) - (Number(pool.wai) || 0), 0),
            0,
          ) / validWeight,
        )
      : 0
    const combinedNoWaiRate = noWaiWeight
      ? (
          logData.reduce(
            (sum, pool) =>
              sum +
              (Number(pool.noWaiRate) || 0) *
                Math.max((Number(pool.fiveNum) || 0) - (Number(pool.bigNum) || 0), 0),
            0,
          ) / noWaiWeight
        ).toFixed(1)
      : "0.0"
    const combinedUsed = logData.reduce((sum, pool) => {
      const up = pool.luckPercentSource === "up"
      const num = up
        ? Math.max((Number(pool.fiveNum) || 0) - (Number(pool.wai) || 0), 0)
        : Number(pool.fiveNum) || 0
      const avg = up ? Number(pool.isvalidNum) || 0 : Number(pool.fiveAvg) || 0
      return sum + avg * num
    }, 0)
    const combinedNum = logData.reduce(
      (sum, pool) =>
        sum +
        (pool.luckPercentSource === "up"
          ? Math.max((Number(pool.fiveNum) || 0) - (Number(pool.wai) || 0), 0)
          : Number(pool.fiveNum) || 0),
      0,
    )
    const combinedLuckPercent =
      combinedNum > 0
        ? Math.round(
            this.luckPercentOf(this.luckDist(this.luckModel(301), true), combinedNum, combinedUsed),
          )
        : 0
    const combinedLuckRating =
      combinedLuckPercent >= 85
        ? "极欧"
        : combinedLuckPercent >= 70
          ? "很欧"
          : combinedLuckPercent >= 55
            ? "偏欧"
            : combinedLuckPercent >= 40
              ? "普通"
              : "偏非"
    const combinedLuckTitle = `超过 ${combinedLuckPercent}% 旅行者`
    const combinedLuckImage = `html/gacha/imgs/luck/${combinedLuckPercent >= 92 ? 3 : combinedLuckPercent >= 80 ? 1 : combinedLuckPercent >= 68 ? 7 : combinedLuckPercent >= 55 ? 5 : combinedLuckPercent >= 42 ? 14 : combinedLuckPercent >= 30 ? 12 : combinedLuckPercent >= 18 ? 13 : 8}.jpg`
    return {
      ...logData[0],
      data: logData,
      poolNum: logData.length,
      totalNum,
      combinedFiveAvg,
      combinedIsvalidNum,
      combinedNoWaiRate,
      combinedLuckPercent,
      combinedLuckRating,
      combinedLuckTitle,
      combinedLuckImage,
    }
  }

  getPool(type, typeName) {
    // The upstream history walks newest to oldest. SQLite returns ascending IDs.
    this.all = this.records.filter(row => Number(row.uigf_gacha_type) === type).reverse()
    let data = this.analyse()
    data.type = type
    data.typeName = typeName
    /** 渲染数据 */
    const analysed = data
    const fiveAvg = Number(analysed.fiveAvg) || 0
    const noWaiRate = Math.max(0, Math.min(100, Number(analysed.noWaiRate) || 0))
    data = this.randData(data)
    const model = this.luckModel(type)
    const upNum = Math.max((Number(analysed.fiveNum) || 0) - (Number(analysed.wai) || 0), 0)
    const useUp = model.upRate > 0 && upNum > 0
    const luckRaw = useUp
      ? this.luckPercentOf(
          this.luckDist(model, true),
          upNum,
          (Number(analysed.isvalidNum) || 0) * upNum,
        )
      : this.luckPercentOf(
          this.luckDist(model, false),
          Number(analysed.fiveNum) || 0,
          fiveAvg * (Number(analysed.fiveNum) || 0),
        )
    const luckPercent = luckRaw === false ? 0 : Math.round(luckRaw)
    data.luckPercentSource = useUp ? "up" : "five"
    data.luckPercent = luckPercent
    data.luckRating =
      luckPercent >= 85
        ? "极欧"
        : luckPercent >= 70
          ? "很欧"
          : luckPercent >= 55
            ? "偏欧"
            : luckPercent >= 40
              ? "普通"
              : "偏非"
    data.luckTitle = `超过 ${luckPercent}% 旅行者`
    data.luckImage = `html/gacha/imgs/luck/${luckPercent >= 92 ? 3 : luckPercent >= 80 ? 1 : luckPercent >= 68 ? 7 : luckPercent >= 55 ? 5 : luckPercent >= 42 ? 14 : luckPercent >= 30 ? 12 : luckPercent >= 18 ? 13 : 8}.jpg`
    data.type = type
    data.typeName = typeName
    data.allNum = Number(data.allNum) || 0
    data.fiveAvg = fiveAvg
    data.noWaiRate = noWaiRate.toFixed(1)
    data.fiveNum = Number(analysed.fiveNum) || 0
    data.isvalidNum = Number(analysed.isvalidNum) || 0
    data.wai = Number(analysed.wai) || 0
    data.bigNum = Number(analysed.bigNum) || 0
    data.luckPercent = luckPercent
    data.luckRating = data.luckRating || "普通"
    data.luckTitle = data.luckTitle || `超过 ${luckPercent}% 旅行者`
    data.luckImage =
      data.luckImage ||
      `html/gacha/imgs/luck/${luckPercent >= 92 ? 3 : luckPercent >= 80 ? 1 : luckPercent >= 68 ? 7 : luckPercent >= 55 ? 5 : luckPercent >= 42 ? 14 : luckPercent >= 30 ? 12 : luckPercent >= 18 ? 13 : 8}.jpg`
    data.firstTime = data.firstTime || "暂无"
    data.lastTime = data.lastTime || "暂无"
    return data
  }

  // 与 miao GachaLuck 相同：官方基础概率 + 软保底，算花费抽数多于你的玩家占比
  luckModel(type) {
    const models = {
      301: { base: 0.006, soft: 74, step: 0.06, hard: 90, upRate: 0.55 },
      302: { base: 0.007, soft: 63, step: 0.07, hard: 80, upRate: 0.75 },
      200: { base: 0.006, soft: 74, step: 0.06, hard: 90 },
      500: { base: 0.006, soft: 74, step: 0.06, hard: 90 },
      11: { base: 0.006, soft: 74, step: 0.06, hard: 90, upRate: 0.5 },
      12: { base: 0.008, soft: 66, step: 0.07, hard: 80, upRate: 0.75 },
      1: { base: 0.006, soft: 74, step: 0.06, hard: 90 },
    }
    return models[type] || models[301]
  }

  luckConv(a, b, limit) {
    const ret = new Array(Math.min(a.length + b.length - 1, limit + 1)).fill(0)
    for (let i = 0; i < a.length && i <= limit; i++) {
      if (!a[i]) continue
      for (let j = 0; j < b.length && i + j <= limit; j++) {
        ret[i + j] += a[i] * b[j]
      }
    }
    return ret
  }

  luckDist(model, up) {
    const five = [0]
    let survive = 1
    for (let i = 1; i <= model.hard; i++) {
      const p =
        i >= model.hard ? 1 : Math.min(1, model.base + Math.max(0, i - model.soft + 1) * model.step)
      five[i] = survive * p
      survive *= 1 - p
    }
    if (!up || !model.upRate) return five
    const twice = this.luckConv(five, five, model.hard * 2)
    return twice.map((v, i) => (five[i] || 0) * model.upRate + v * (1 - model.upRate))
  }

  luckPercentOf(dist, num, used) {
    if (!(num > 0) || !(used > 0)) return false
    const mean = dist.reduce((sum, p, i) => sum + p * i, 0)
    const variance = dist.reduce((sum, p, i) => sum + p * (i - mean) * (i - mean), 0)
    if (num > 50) {
      const z = (used - num * mean) / Math.sqrt(num * variance)
      const t = 1 / (1 + 0.2316419 * Math.abs(z))
      const d = 0.3989422804014327 * Math.exp((-z * z) / 2)
      const tail =
        d *
        t *
        (0.31938153 + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))))
      const cdf = z > 0 ? 1 - tail : tail
      return Math.min(100, Math.max(0, (1 - cdf) * 100))
    }
    let total = [1]
    for (let i = 0; i < num; i++) total = this.luckConv(total, dist, used)
    let below = 0
    for (let i = 0; i < used && i < total.length; i++) below += total[i]
    return Math.min(100, Math.max(0, (1 - below - (total[used] || 0) / 2) * 100))
  }

  /** 统计计算记录 */
  analyse() {
    let fiveLog = []
    const fourLog = Object.create(null)
    let fiveNum = 0
    let fourNum = 0
    let fiveLogNum = 0
    let fourLogNum = 0
    let noFiveNum = 0
    let noFourNum = 0
    let wai = 0 // 歪
    let weaponNum = 0
    let weaponFourNum = 0
    let allNum = this.all.length
    let bigNum = 0
    let game = this.e?.game
    let weaponYear = 0
    let weaponPrev = ""

    for (const row of this.all) {
      let val = row
      if (!val.name || !val.item_type || !val.rank_type) {
        // UIGF v4 imports may contain only an item ID.
        const lookup = val.item_id || val.name
        const known = Character.get(lookup, game) || Weapon.get(lookup, game)
        val = {
          ...row,
          name: row.name || known?.name || "未知",
          rank_type: row.rank_type || known?.star || 3,
          item_type: row.item_type || (known instanceof Weapon ? (this.e.isSr ? "光锥" : "武器") : "角色"),
        }
      }
      this.role = val
      if (val.rank_type == 4) {
        fourNum++
        if (noFourNum == 0) {
          noFourNum = fourLogNum
        }
        fourLogNum = 0
        if (fourLog[val.name]) {
          fourLog[val.name]++
        } else {
          fourLog[val.name] = 1
        }
        if (val.item_type == "武器" || val.item_type == "光锥") {
          weaponFourNum++
        }
      }
      fourLogNum++

      if (val.rank_type == 5) {
        fiveNum++
        if (fiveLog.length > 0) {
          fiveLog[fiveLog.length - 1].num = fiveLogNum
        } else {
          noFiveNum = fiveLogNum
        }
        fiveLogNum = 0
        let isUp = false
        if (val.item_type == "武器" || val.item_type == "光锥") {
          isUp = Boolean(val.isUp ?? val.is_up ?? val.is_up_item)
          if (!isUp && val.item_type == "武器" && val.time) {
            let rawYear = Number(String(val.time).slice(0, 4))
            let monthDay = String(val.time).slice(5, 10)
            if (rawYear >= 2020) {
              weaponYear = rawYear
            } else if (!weaponYear) {
              weaponYear = new Date().getFullYear()
            } else if (weaponPrev && monthDay > weaponPrev) {
              weaponYear--
            }
            weaponPrev = monthDay
            let when = `${weaponYear}-${String(val.time).slice(5)}`
            let banner = poolDetail.find(pool => when >= pool.from && when <= pool.to)
            isUp = Boolean(banner?.weapon5?.includes(val.name))
          }
        }
        // 歪了多少个
        if (val.item_type == "角色") {
          if (val.name === "未知") {
            isUp = false
          } else if (this.checkIsUp()) {
            isUp = true
          } else {
            wai++
          }
        } else {
          weaponNum++
        }

        const item = (val.item_type === "角色" ? Character : Weapon).get(val.name, game)
        fiveLog.push({
          name: val.name,
          icon: (val.item_type === "角色" ? item?.imgs?.face : item?.imgs?.icon) || "",
          abbrName: item?.abbr || val.name,
          item_type: val.item_type,
          num: 0,
          isUp,
        })
      }
      fiveLogNum++
    }
    if (fiveLog.length > 0) {
      fiveLog[fiveLog.length - 1].num = fiveLogNum

      // Delete unknown five-stars without skipping adjacent entries.
      for (const entry of fiveLog) {
        if (entry.name === "未知") {
          allNum -= entry.num
          fiveNum--
          if (entry.item_type !== "角色") weaponNum--
        }
      }
      fiveLog = fiveLog.filter(entry => entry.name !== "未知")
      for (const [index, entry] of fiveLog.entries()) {
        const previous = fiveLog[index + 1]
        entry.minimum = Boolean(previous && !previous.isUp)
        if (entry.minimum) bigNum++
      }
    } else {
      // 没有五星
      noFiveNum = allNum
    }

    // 四星最多
    let four = []
    for (let i in fourLog) {
      four.push({
        name: i,
        num: fourLog[i],
      })
    }
    four = four.sort((a, b) => {
      return b.num - a.num
    })

    if (four.length <= 0) {
      four.push({ name: "无", num: 0 })
    }

    let fiveAvg = 0
    let fourAvg = 0
    if (fiveNum > 0) {
      fiveAvg = Math.round((allNum - noFiveNum) / fiveNum)
    }
    if (fourNum > 0) {
      fourAvg = Math.round((allNum - noFourNum) / fourNum)
    }
    // 有效抽卡
    let isvalidNum = 0

    if (fiveNum > 0 && fiveNum > wai) {
      if (fiveLog.length > 0 && !fiveLog[0].isUp) {
        isvalidNum = Math.round((allNum - noFiveNum - fiveLog[0].num) / (fiveNum - wai))
      } else {
        isvalidNum = Math.round((allNum - noFiveNum) / (fiveNum - wai))
      }
    }

    let upYs = isvalidNum * 160
    if (upYs >= 10000) {
      upYs = (upYs / 10000).toFixed(2) + "w"
    } else {
      upYs = upYs.toFixed(0)
    }

    // 小保底不歪概率
    let noWaiRate = 0
    if (fiveNum > 0) {
      noWaiRate = fiveNum > bigNum ? (fiveNum - bigNum - wai) / (fiveNum - bigNum) : 0
      noWaiRate = (noWaiRate * 100).toFixed(1)
    }
    let firstTime = this.all[this.all.length - 1]?.time.substring(0, 16)
    let lastTime = this.all[0]?.time.substring(0, 16)

    return {
      allNum,
      noFiveNum,
      noFourNum,
      fiveNum,
      fourNum,
      bigNum,
      fiveAvg,
      fourAvg,
      wai,
      isvalidNum,
      maxFour: four[0],
      weaponNum,
      weaponFourNum,
      firstTime,
      lastTime,
      fiveLog,
      upYs,
      noWaiRate,
    }
  }

  checkIsUp() {
    if (
      [
        "莫娜",
        "七七",
        "迪卢克",
        "琴",
        "姬子",
        "杰帕德",
        "彦卿",
        "白露",
        "瓦尔特",
        "克拉拉",
        "布洛妮娅",
      ].includes(this.role.name)
    ) {
      return false
    }
    let role5join = {
      刻晴: [
        {
          start: "2021-02-17 18:00:00",
          end: "2021-03-02 15:59:59",
        },
      ],
      提纳里: [
        {
          start: "2022-08-24 06:00:00",
          end: "2022-09-09 17:59:59",
        },
      ],
      迪希雅: [
        {
          start: "2023-03-01 06:00:00",
          end: "2023-03-21 17:59:59",
        },
      ],
      梦见月瑞希: [
        {
          start: "2025-02-12 06:00:00",
          end: "2025-03-04 17:59:59",
        },
      ],
      希儿: [
        {
          start: "2023-04-26 06:00:00",
          end: "2023-05-17 17:59:59",
        },
        {
          start: "2023-10-27 12:00:00",
          end: "2023-11-14 14:59:59",
        },
      ],
      刃: [
        {
          start: "2023-07-19 06:00:00",
          end: "2023-08-09 11:59:59",
        },
        {
          start: "2023-12-27 06:00:00",
          end: "2024-01-17 11:59:59",
        },
      ],
      符玄: [
        {
          start: "2023-09-20 12:00:00",
          end: "2023-10-10 14:59:59",
        },
        {
          start: "2024-05-29 12:00:00",
          end: "2024-06-18 14:59:59",
        },
      ],
      银狼: [
        {
          start: "2023-06-07 06:00:00",
          end: "2023-06-28 11:59:59",
        },
        {
          start: "2023-12-06 12:00:00",
          end: "2023-12-26 14:59:59",
        },
        {
          start: "2025-02-05 12:00:00",
          end: "2025-02-25 14:59:59",
        },
        {
          start: "2025-09-02 12:00:00",
          end: "2025-09-23 14:59:59",
        },
      ],
      银枝: [
        {
          start: "2023-12-06 12:00:00",
          end: "2023-12-26 14:59:59",
        },
        {
          start: "2024-07-10 12:00:00",
          end: "2024-07-31 14:59:59",
        },
      ],
      云璃: [
        {
          start: "2024-07-31 06:00:00",
          end: "2024-08-21 11:59:59",
        },
        {
          start: "2025-02-26 06:00:00",
          end: "2025-03-19 11:59:59",
        },
      ],
    }
    if (role5join[this.role.name]) {
      for (const period of role5join[this.role.name]) {
        const start = new Date(period.start).getTime()
        const end = new Date(period.end).getTime()
        const logTime = new Date(this.role.time).getTime()

        if (logTime >= start && logTime <= end) {
          return true
        }
      }
      return false
    }
    return true
  }

  /** 渲染数据 */
  randData(data) {
    const type = data.type || this.type
    const typeName = data.typeName || this.typeName
    const max = type === 12 || type === 22 || type === 302 ? 80 : 90
    let line = []
    let weapon = this.e.isSr ? "光锥" : "武器"
    //最非，最欧
    let maxValue, minValue

    if (data && data.fiveLog) {
      const filteredFiveLog = data.fiveLog.filter(item => item.num !== 0)

      if (filteredFiveLog.length > 0) {
        maxValue = Math.max(...filteredFiveLog.map(item => item.num))
        minValue = Math.min(...filteredFiveLog.map(item => item.num))
      } else {
        if (data.fiveLog[0]) {
          maxValue = data.fiveLog[0].num
          minValue = data.fiveLog[0].num
        } else {
          maxValue = 0
          minValue = 0
        }
      }
    } else {
      maxValue = 0
      minValue = 0
    }

    if ([301, 11, 21].includes(type)) {
      line = [
        [
          { lable: "未出五星", num: data.noFiveNum, unit: "抽" },
          { lable: "五星", num: data.fiveNum, unit: "个" },
          { lable: "五星平均", num: data.fiveAvg, unit: "抽", color: data.fiveColor },
          { lable: "小保底不歪", num: data.noWaiRate + "%", unit: "" },
          { lable: "最非", num: maxValue, unit: "抽" },
        ],
        [
          { lable: "未出四星", num: data.noFourNum, unit: "抽" },
          { lable: "五星常驻", num: data.wai, unit: "个" },
          { lable: "UP平均", num: data.isvalidNum, unit: "抽" },
          { lable: `UP花费${this?.e?.isSr ? "星琼" : "原石"}`, num: data.upYs, unit: "" },
          { lable: "最欧", num: minValue, unit: "抽" },
        ],
      ]
    }
    // 常驻池
    if ([200, 1].includes(type)) {
      line = [
        [
          { lable: "未出五星", num: data.noFiveNum, unit: "抽" },
          { lable: "五星", num: data.fiveNum, unit: "个" },
          { lable: "五星平均", num: data.fiveAvg, unit: "抽", color: data.fiveColor },
          { lable: `五星${weapon}`, num: data.weaponNum, unit: "个" },
          { lable: "最非", num: maxValue, unit: "抽" },
        ],
        [
          { lable: "未出四星", num: data.noFourNum, unit: "抽" },
          { lable: "四星", num: data.fourNum, unit: "个" },
          { lable: "四星平均", num: data.fourAvg, unit: "抽" },
          { lable: "四星最多", num: data.maxFour.num, unit: data.maxFour.name.slice(0, 4) },
          { lable: "最欧", num: minValue, unit: "抽" },
        ],
      ]
    }
    // 武器池
    if ([302, 12, 22].includes(type)) {
      line = [
        [
          { lable: "未出五星", num: data.noFiveNum, unit: "抽" },
          { lable: "五星", num: data.fiveNum, unit: "个" },
          { lable: "五星平均", num: data.fiveAvg, unit: "抽", color: data.fiveColor },
          { lable: `四星${weapon}`, num: data.weaponFourNum, unit: "个" },
          { lable: "最非", num: maxValue, unit: "抽" },
        ],
        [
          { lable: "未出四星", num: data.noFourNum, unit: "抽" },
          { lable: "四星", num: data.fourNum, unit: "个" },
          { lable: "四星平均", num: data.fourAvg, unit: "抽" },
          { lable: "四星最多", num: data.maxFour.num, unit: data.maxFour.name.slice(0, 4) },
          { lable: "最欧", num: minValue, unit: "抽" },
        ],
      ]
    }
    // 集录池
    if ([500].includes(type)) {
      line = [
        [
          { lable: "未出五星", num: data.noFiveNum, unit: "抽" },
          { lable: "五星", num: data.fiveNum, unit: "个" },
          { lable: "五星平均", num: data.fiveAvg, unit: "抽", color: data.fiveColor },
          { lable: `四星${weapon}`, num: data.weaponFourNum, unit: "个" },
          { lable: "最非", num: maxValue, unit: "抽" },
        ],
        [
          { lable: "未出四星", num: data.noFourNum, unit: "抽" },
          { lable: "四星", num: data.fourNum, unit: "个" },
          { lable: "四星平均", num: data.fourAvg, unit: "抽" },
          { lable: "四星最多", num: data.maxFour.num, unit: data.maxFour.name.slice(0, 4) },
          { lable: "最欧", num: minValue, unit: "抽" },
        ],
      ]
    }
    // 新手池
    if ([100, 2].includes(type)) {
      line = [
        [
          { lable: "未出五星", num: data.noFiveNum, unit: "抽" },
          { lable: "五星", num: data.fiveNum, unit: "个" },
          { lable: "五星平均", num: data.fiveAvg, unit: "抽", color: data.fiveColor },
          { lable: `五星${weapon}`, num: data.weaponNum, unit: "个" },
          { lable: "最非", num: maxValue, unit: "抽" },
        ],
        [
          { lable: "未出四星", num: data.noFourNum, unit: "抽" },
          { lable: "四星", num: data.fourNum, unit: "个" },
          { lable: "四星平均", num: data.fourAvg, unit: "抽" },
          { lable: "四星最多", num: data.maxFour.num, unit: data.maxFour.name.slice(0, 4) },
          { lable: "最欧", num: minValue, unit: "抽" },
        ],
      ]
    }
    return {
      saveId: this.uid,
      uid: this.uid,
      type,
      typeName,
      allNum: data.allNum,
      firstTime: data.firstTime,
      lastTime: data.lastTime,
      fiveLog: data.fiveLog,
      fiveNum: data.fiveNum,
      fiveAvg: data.fiveAvg,
      isvalidNum: data.isvalidNum,
      noWaiRate: data.noWaiRate,
      wai: data.wai,
      bigNum: data.bigNum,
      luckPercent: data.luckPercent,
      luckRating: data.luckRating,
      luckTitle: data.luckTitle,
      luckImage: data.luckImage,
      line,
      hasMore: false,
      max,
    }
  }
}
