import {Abyss, Avatar, HardChallenge, RoleCombat} from './runtime/models/index.js'

function details(ids, rows) {
  return Object.fromEntries(ids.flatMap(id => {
    const row = ['10000005', '10000007', '20000000'].includes(String(id))
      ? rows['10000005'] || rows['10000007'] || rows[id]
      : rows[id]
    return row ? [[id, new Avatar(row, 'gs').getDetail()]] : []
  }))
}

function hardAvatars(report, rows) {
  const own = details(report.getAvatars(), rows)
  const avatars = {}
  for (const [index, challenge] of report.challs.entries()) {
    for (const member of challenge.avatars) {
      const id = member.avatar_id
      const key = member.card_key = `${index}:${id}`
      if (avatars[key]) continue
      // The fixed model's fake-character merge assumes one occurrence of each ID.
      const roster = Object.create(report)
      roster.challs = [{avatars: [member]}]
      const card = roster.addFakeCharacters(own)[id]
      if (!card.weapon?.name) card.equipmentUnknown = true
      avatars[key] = card
    }
    for (const highlight of challenge.best_avatars) {
      highlight.card_key = `${index}:${highlight.avatar_id}`
    }
  }
  return report.applyPopularity(avatars)
}

export function battleSummary({mode, uid, record, avatars, popularity}) {
  if (mode === 'miaoHard') {
    const report = new HardChallenge(record, popularity)
    return {uid, hard: report.getData(), avatars: hardAvatars(report, avatars)}
  }
  if (mode === 'miaoTheater') {
    const report = new RoleCombat(record)
    return {uid, role: report.getData(), avatars: {...details(report.getOwnAvatars(), avatars), ...report.getOtherAvatarsData()}}
  }
  const report = new Abyss(record)
  const abyss = report.getData()
  const titles = {dmg:'最强一击', takeDmg:'最高承伤', defeat:'最多击破', e:'元素战技', q:'元素爆发'}
  const stat = Object.entries(titles).flatMap(([key, title]) => {
    const row = abyss.stat[key]
    if (!row?.id) return key === 'dmg' || key === 'takeDmg' ? [] : [{}]
    const value = key === 'dmg' || key === 'takeDmg' ? (row.value / 10000).toFixed(1) + ' W' : row.value + '次'
    return [{title, id:row.id, value}]
  })
  return {uid, abyss, stat, avatars:details(report.getAvatars(), avatars), totalCount:0}
}
