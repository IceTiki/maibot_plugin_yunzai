import fs from 'node:fs'
import lodash from 'lodash'
import moment from 'moment'
import {Character, Weapon} from './runtime/models/index.js'

const config = JSON.parse(fs.readFileSync(new URL('./record-config.json',import.meta.url)))
const regions = '蒙德 璃月 雪山 稻妻 渊下宫 层岩巨渊 层岩地下 须弥 枫丹 沉玉谷 来歆山 沉玉谷·南陵 沉玉谷·上谷 旧日之海 纳塔 远古圣山 挪德卡莱 风息山 空之神殿 至冬'.split(' ')
const chestTypes = ['common_chest','exquisite_chest','precious_chest','luxurious_chest','magic_chest']
const oculusTypes = ['anemoculus','geoculus','electroculus','dendroculus','hydroculus','pyroculus','moonoculus','iceculus']
const chestLabels = ['普通宝箱','精致宝箱','珍贵宝箱','华丽宝箱','奇馈宝箱']
const cell = (lable,num,extra) => ({lable,num,extra})
const percent = place => (Number(place.exploration_percentage || 0)/10)+'%'

function geography(data) {
  return [...(data.world_explorations || [])].sort((a,b) => b.id-a.id)
    .map(row => ({
      ...row,
      name: regions[row.id-1] || lodash.truncate(row.name, {length:6})
    }))
}
function inventory(stats,keys,labels) {
  return keys.map((key,i) => cell(labels[i],stats[key+'_number'],config.limits[key]))
}
function explorationRows(places) {
  const reputation = new Set(['蒙德','璃月','稻妻','须弥','枫丹'])
  const offerings = new Set(['雪山','稻妻','层岩巨渊','须弥','枫丹','沉玉谷','纳塔','空之神殿'])
  const children = {6:[7],10:[13,12,11]}
  return places.filter(p => ![7,11,12,13].includes(p.id)).map(place => {
    const {name,id} = place
    const line = id === 10 ? [] : [{name,text:percent(place)}]
    if (reputation.has(name)) line.push({name:'声望',text:place.level+'级'})
    for (const childId of children[id] || []) {
      const child = places.find(p => p.id === childId)
      if (child) line.push({name:child.name,text:percent(child)})
    }
    const offering = place.offerings?.[0]
    if (offerings.has(name) && offering) {
      const short = ['流明石','摹忆中枢'].find(word => offering.name?.includes(word))
      line.push({name:short || offering.name,text:offering.level+'级'})
    }
    return {name,line}
  })
}
function theaterProgress(stat) {
  if (!stat?.is_unlock) return '未解锁'
  if (!stat.has_detail_data) return '-'
  return '第'+stat.max_round_id+'幕'+(stat.tarot_finished_cnt > 0 ? ' 圣牌'+stat.tarot_finished_cnt : '')
}

export class RecordView {
  constructor({uid,sender,user,avatarUrl}) {
    Object.assign(this,{uid,sender,user,avatar:avatarUrl})
  }

  roleCardData(data) {
    const stats = data.stats || {}
    const chests = inventory(stats,chestTypes,chestLabels)
    const places = geography(data).map(p => cell(p.name,percent(p)))
    const oculi = inventory(stats,oculusTypes,[...'风岩雷草水火月冰'].map(s => s+'神瞳'))
    const total = chests.reduce((n,c) => n+(Number(c.num)||0),0)
    const line = [[cell('活跃天数',stats.active_day_number),cell('成就',stats.achievement_number),
      cell('角色数',stats.avatar_number),cell('等级',data.role?.level ?? 0),cell('总宝箱',total)],
      [chests[3],chests[2],chests[1],chests[0],chests[4],cell('传送点',stats.way_point_number)],
      places.slice(0,5),[...places.slice(5),...oculi.reverse(),cell('秘境',stats.domain_number)].slice(0,5)]
    const avatars = (data.avatars || []).slice(0,8).map(v => {
      const name = Number(v.id) === 10000005 ? '空' : Number(v.id) === 10000007 ? '荧' : v.name
      const char = (name && Character.get(name,'gs')) || Character.get(v.id,'gs')
      const displayName = name || char?.name
      return {
        ...v,
        name: displayName,
        img: char?.imgs?.gacha || '/common/item/face.webp',
        element: config.elements[displayName]
      }
    })
    const name = (this.sender || '').replace(this.uid, '').trim()
    return {uid:this.uid,user_id:this.user,name,line,avatars}
  }

  roleExploreData([data,basicInfo]) {
    const s = data.stats, role = data.role || {}
    const chests = inventory(s,chestTypes,chestLabels)
    const oculi = inventory(s,oculusTypes,[...'风岩雷草水火月冰'].map(v=>v+'神瞳'))
    const total = chests.reduce((n,c) => n+(Number(c.num)||0),0)
    const capacity = chests.reduce((n,c) => n+c.extra,0)
    const rate = lodash.round(total*100/capacity,2)
    const rank = [60,70,80,90].filter(min => rate >= min).length
    const grade = cell('宝箱获取率','DCBAS'[rank]+(rank ? '['+rate+'%]' : ''))
    grade.color = ['#12a182','#2775b6','#806d9e','#c04851','#f86b1d'][rank]
    const days = 1+Math.floor((Date.now()-Date.UTC(2020,8,15))/86400000)
    const hard = s.hard_challenge
    const challenge = !hard?.is_unlock ? '未解锁' : hard.has_data ? ['I','II','III','IV','V','VI'][hard.difficulty-1] : '-'
    const line = [[cell('活跃天数',s.active_day_number,days),cell('深境螺旋',s.spiral_abyss),
      cell('幻想真境剧诗',theaterProgress(s.role_combat)),cell('幽境危战',challenge)],
      [cell('角色数',s.avatar_number,config.limits.avatar),cell('满好感角色',s.full_fetter_avatar_num,s.avatar_number-3),
       ...inventory(s,['way_point','domain','achievement'],['传送点','秘境','成就'])],
      [cell('宝箱总数',total,capacity),grade,...chests.slice(0,3)], [...chests.slice(3),...oculi.slice(0,3)],oculi.slice(3)]
    const home = data.homes?.[0]
    if (home) line.push([cell('家园等级',home.level),cell('最高仙力',home.comfort_num),cell('洞天名称',home.comfort_level_name),
      cell('获得摆设',home.item_num),cell('历史访客',home.visit_num)])
    return {uid:this.uid,avatar:this.avatar,gamename:role.nickname ?? 0,gamelevel:role.level ?? 0,gamefwq:role.region,
      line,basicInfo,explor:explorationRows(geography(data))}
  }

  dealData(avatars) {
    const count = Object.fromEntries(['five','four','three','单手剑','双手剑','长柄武器','弓','法器'].map(k=>[k,0]))
    const list = []
    for (const owner of avatars) {
      const w = owner.weapon
      if (!w || w.rarity <= 1) continue
      if (w.rarity >= 3 && w.rarity <= 5) count[['three','four','five'][w.rarity-3]]++
      if (Object.hasOwn(count,w.type_name)) count[w.type_name]++
      const char = Character.get(owner.id,'gs'), weapon = Weapon.get(w.name,'gs')
      if (!char || !weapon) continue
      const refine = w.affix_level || 1
      list.push({role_name:char.abbr,role_icon:char.side,role_rarity:Math.min(owner.rarity,5),
        role_level:owner.level,name:w.name,icon:weapon.icon,showName:weapon.abbr,level:w.level,rarity:w.rarity,
        affix_level:refine,sort:w.rarity*1e6+refine*1e5+w.level*1e3+Math.min(owner.rarity,5)*100+owner.level,
        tie:w.level+(w.rarity-4)*20+(w.level>=20 ? owner.level : 0)+(config.eventWeapons.includes(w.name) ? 0 : refine*5)})
    }
    return {count,list:list.sort((a,b)=>b.sort-a.sort || b.tie-a.tie)}
  }

  abyssData(data) {
    const stars = data.floors.filter(v=>v.index>=9).map(v=>v.star)
    const ranks = {}
    for (const key of ['damage','take_damage','defeat','normal_skill','energy_skill']) {
      const first = data[key+'_rank']?.[0]
      const char = Character.get(first?.avatar_id || 10000007,'gs')
      const n = Number(first?.value || 0)
      ranks[key] = {name:char?.abbr,icon:char?.side,num:n>1000 ? (n/10000).toFixed(1)+' w' : n}
    }
    const list = (data.reveal_rank || []).map(v => {
      const char = Character.get(v.avatar_id,'gs')
      return {...v,name:char?.abbr,icon:char?.face}
    })
    return {uid:this.uid,time:moment.unix(data.start_time).utcOffset(480).format('M月'),
      total_star:stars.reduce((n,v)=>n+v,0)+'（'+stars.join('-')+'）',max_floor:data.max_floor,
      total_battle_times:data.total_battle_times,list,...ranks}
  }

  abyssFloorData(floor,index) {
    const cons = new Map((index.avatars || []).map(v=>[String(v.id),v.actived_constellation_num]))
    const list = floor.levels.filter(room => room.battles?.length>=2).map(room => ({
      ...room,time:moment.unix(room.battles[0].timestamp).utcOffset(480).format('YYYY-MM-DD HH:mm:ss'),
      battles:room.battles.map(battle=>({...battle,avatars:battle.avatars.map(v=>{
        const char = Character.get(v.id,'gs')
        return {...v,name:char?.abbr,icon:char?.face,life:cons.get(String(v.id)) || 0}
      })}))
    }))
    return {floor,list}
  }
}
