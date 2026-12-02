// Run from the full reference Yunzai deployment. Its original model dependencies stay local.
import fs from 'node:fs'
import path from 'node:path'
import {pathToFileURL} from 'node:url'

const game = process.argv[2]
const root = path.resolve('plugins/miao-plugin')
const load = file => import(pathToFileURL(path.join(root, file)).href)
global.logger = new Proxy({}, {get: () => () => {}})
global.Bot = {uin:'0', config:{}, logger}
global.plugin = class {}

for (const name of ['gs','sr']) {
  for (const type of ['artifact','character','material','weapon']) {
    await load(`resources/meta-${name}/${type}/index.js`)
  }
}
const {Avatar} = await load('models/index.js')
const output = []
for (const raw of JSON.parse(fs.readFileSync(0, 'utf8'))) {
  const avatar = new Avatar(raw, game)
  if (!avatar.isProfile || !avatar.attr) {
    output.push(null)
    continue
  }
  const enemyLv = game === 'gs' ? 103 : 80
  const damage = await avatar.calcDmg({enemyLv})
  const single = damage && await avatar.calcDmg({enemyLv, mode:'single'})
  const score = avatar.getArtisMark(true)
  output.push({name:avatar.name, level:avatar.level, cons:avatar.cons, weapon:avatar.weapon?.name,
    attr:avatar.attr, mark:score?.mark, rank_damage:single?.avg, artifacts:score?.artis, damage:damage?.ret || []})
}
// The reference package opens file watchers during import.
await new Promise(resolve => process.stdout.write('REFERENCE_RESULT='+JSON.stringify(output)+'\n',resolve))
process.exit(0)
