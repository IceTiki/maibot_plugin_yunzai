import {Avatar} from './runtime/models/index.js'
import {Format} from './runtime/components/index.js'

function damageScore(avg) {
  // Redis receives the displayed value with percent signs removed.
  const score = Number(String(avg ?? '').replaceAll('%', ''))
  return Number.isFinite(score) ? score : 0
}

function displayTitle(title = '') {
  if (title.length > 10) title = title.replace(/[ ·]/g, '')
  return title.length > 10 ? title.replace(/伤害$/, '') : title
}

export async function rankRows({batch, game}) {
  const rows = []
  for (const {uid, avatar} of batch) {
    const p = new Avatar(avatar, game)
    if (!p.isProfile) continue
    const mark = p.getArtisMark(false)
    const damage = p.hasDmg && await p.calcDmg({enemyLv: game === 'sr' ? 80 : 103, mode: 'single'})
    rows.push({uid, id: String(avatar.id), values: {
      mark: Number(mark?.mark) || 0, damage: damageScore(damage?.avg),
      crit: mark?._crit || 0, valid: mark?._valid || 0},
      dmgTitle: damage?.title || '', dmgType: damage?.type, avg: damage?.avg || 0})
  }
  return rows
}

export function rankView(input) {
  const {game, members, metric, character, started, limit} = input
  const list = members.map((row, i) => {
    const p = new Avatar(row.avatar, game)
    const mark = p.getArtisMark(false)
    const score = {crit: mark._crit * 6.6044, valid: mark._valid}[metric] ?? mark._mark
    return {...p.getData('id,star,name,sName,level,fetter,cons,weapon,elem,talent,artisSet,imgs'),
      uid: row.uid, isMax: !character, artisMark: mark, score: score || 0, qqFace: row.qqFace,
      _formatmark: Format.comma(score || 0, 1),
      dmg: row.avg ? {title: displayTitle(row.dmgTitle), avg: row.dmgType === 'text' ? row.avg : Format.comma(row.avg, 1), rank: i + 1} : false}
  })
  if (character && metric !== 'damage') {
    // The original view reverses a stable ascending sort after loading Redis candidates.
    list.sort((a, b) => a.score - b.score).reverse()
  } else if (!character) {
    list.sort((a, b) => (a.uid === b.uid ? 0 : a.uid < b.uid ? -1 : 1) || b.star - a.star || a.id - b.id)
  }
  const isMemosprite = character?.weapon === '记忆'
  const isJoy = character?.weapon === '欢愉'
  const width = game === 'gs' ? 820 : isMemosprite || isJoy ? 970 : 900
  return {game, mode: metric === 'damage' ? 'dmg' : metric, title: input.title, list, isMemosprite, isJoy,
    bodyContainerStyle: '<style>body .container {width: ' + width + 'px}</style>',
    rankCfg: {time: started, number: limit, limitTxt: input.limitText || '无限制'},
    elem: character?.elem || (game === 'sr' ? 'sr' : 'hydro'), bodyClass: character ? 'char-' + character.name : ''}
}
