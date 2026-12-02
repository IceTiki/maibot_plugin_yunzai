import fs from 'node:fs'
import {createHash} from 'node:crypto'
import path from 'node:path'
import {fileURLToPath, pathToFileURL} from 'node:url'
import template from './vendor/art-template-4.13.2.cjs'
import {chromium} from 'playwright-core'
import {Avatar, Character, Weapon} from './runtime/models/index.js'
import CharTalent from './talent-view.mjs'
import {profileArt} from './panel-gallery.mjs'

const here = path.dirname(fileURLToPath(import.meta.url))
const templates = path.join(here, 'templates')
const genshinResources = path.resolve(process.env.YUNZAI_GENSHIN_RESOURCES || path.join(here, 'genshin-visuals'))
const genshinHashes = JSON.parse(fs.readFileSync(path.join(here, 'genshin-templates.json')))
const noteTemplates = {gs: 'html/player/daily-note-gs.html', sr: 'html/player/daily-note-sr.html', zzz: 'ZZZero/html/dailyNote/note.html'}

function contains(root, name) {
  const relative = path.relative(root, name)
  return relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative)
}

template.defaults.resolveFilename = name => path.resolve(name)
template.defaults.loader = name => {
  if (contains(templates, name)) return fs.readFileSync(name, 'utf8')
  const relative = path.relative(genshinResources, name).split(path.sep).join('/')
  if (!Object.hasOwn(genshinHashes, relative)) throw Error('未知原版模板')
  const raw = fs.readFileSync(name)
  // Git checkouts on Windows may use CRLF while git archive always emits LF.
  const source = raw.toString('utf8').replaceAll('\r\n', '\n')
  if (createHash('sha256').update(source).digest('hex') !== genshinHashes[relative]) throw Error('原版模板版本不匹配')
  return source
}
const resources = fs.realpathSync(process.env.YUNZAI_MIAO_RESOURCES)
const resUrl = pathToFileURL(resources + path.sep).href
const layout = path.join(templates, 'common', 'layout')
const names = {miaoAbyss:'stat/abyss-summary',miaoTheater:'stat/role-summary',miaoHard:'stat/hard-summary',communityCons:'stat/character',communityUsage:'stat/abyss-pct',communityTeam:'stat/abyss-team',tarot:'stat/role-card',tarotTrade:'stat/role-card-exchange',calendar:'wiki/calendar',settings:'admin/index',version:'help/version-info',card:'character/character-card', rank: "character/rank-profile-list", artisList: 'character/artis-list', stats: 'character/profile-stat', roster: 'character/avatar-list',
  talentStats: 'character/profile-stat', material: 'wiki/character-material', today: 'wiki/today-material', grow: 'wiki/character-grow', gachaStat: 'gacha/gacha-stat', gachaDetail: 'gacha/gacha-detail', pool: 'gacha/gacha-info', weapon:'character/profile-detail',profile: 'character/profile-detail', dmg: 'character/profile-detail',
  artis: 'character/artis-mark', help: 'help/index', list: 'character/profile-list',
  wiki: 'wiki/character-wiki', talent: 'wiki/character-talent', cons: 'wiki/character-talent'}

async function viewData(input, avatar) {
  const {mode, game, uid} = input
  if (['miaoAbyss','miaoTheater','miaoHard'].includes(mode)) return (await import('./battle-summary.mjs')).battleSummary(input)
  if (mode === 'tarot' || mode === 'tarotTrade') return input.data
  if (['communityCons','communityUsage','communityTeam'].includes(mode)) {
    const {ownership,usage,teams} = await import('./community-stats.mjs')
    return {communityCons:ownership,communityUsage:usage,communityTeam:teams}[mode](input)
  }
  if (['gachaStat','gachaDetail','pool'].includes(mode)) {
    const {gachaView} = await import('./gacha/view.mjs')
    return gachaView(input)
  }
  if (mode === 'card') {
    const char = Character.get(input.id, game)
    const {bg} = input
    let data = char.getData('id,name,sName')
    if (char.isRelease && avatar?.hasData) {
      data = avatar.getDetail()
      Object.assign(data,{imgs:char.imgs,source:avatar._source,artis:avatar.getArtisDetail(!avatar.hasArtis())})
      if (avatar._time) {
        const moment = (await import('moment')).default
        data.updateTime = moment(avatar._time).format('MM-DD HH:mm')
      }
      if (data.hasTalent) {
        data.talent = avatar.talent
        data.talentMap = ['a','e','q']
        data.crownNum = Object.values(data.talent).filter(t => t.original >= 10).length
      }
    }
    const left = bg.mode === 'left'
    const width = left ? 480 * bg.width / bg.height : 600
    const css = left ? 'img.bg{width:auto;height:480px}' : ''
    return {uid, bg, mode:bg.mode, widthStyle:'<style>html,body,#container{width:'+width+'px} '+css+'</style>',data,
      isRelease:char.isRelease,custom:char.isCustom}
  }
  if (mode === 'calendar') return input.data
  if (mode === 'settings') return {schema:JSON.parse(fs.readFileSync(path.join(here,'settings.json'))),
    cfg:input.cfg,imgPlus:fs.existsSync(path.join(resources,'miao-res-plus')),isMiao:false}
  if (mode === 'version') {
    const changelogs = input.packageChangelogs || JSON.parse(fs.readFileSync(path.join(here,'version.json')))
    return {currentVersion:changelogs[0].version,changelogs,elem:'cryo',packageName:input.packageName}
  }
  if (mode === 'help') return (await import('./help-view.mjs')).helpView(input, resources)
  if (mode === 'rank') return (await import('./rank-view.mjs')).rankView(input)
  if (mode === 'grow') return input.data
  if (['artisList','stats','talentStats','roster','today'].includes(mode)) {
    const {collectionView} = await import('./collection-view.mjs')
    return collectionView(input)
  }
  if (mode === 'list') {
    const updated = new Set(input.updated || [])
    const chars = Object.entries(input.avatars).flatMap(([id, row]) => {
      const char = Character.get(id, game)
      if (!char) return []
      const profile = new Avatar(row, game)
      if (!profile.isProfile || !profile.hasData) return []
      const imgs = char.getImgs(profile.costume)
      return [{...char.getData('id,face,name,abbr,element,star'), face: imgs.qFace || imgs.face,
        groupRank: input.ranks?.[id], level: profile.level, cons: profile.cons, isNew: Number(updated.has(id))}]
    })
    chars.sort((a, b) => b.isNew - a.isNew || b.star - a.star || b.level - a.level || b.id - a.id)
    const hasNew = chars.some(char => char.isNew)
    return {uid, game, chars, hasNew, msg: hasNew ? '获取角色面板数据成功' : '',
      groupRank: Boolean(input.groupRank), allowRank: Boolean(input.allowRank), rankCfg: input.rankCfg || {limitTxt: '无限制'},
      updateTime: input.updateTime || {}, servName: input.source || 'Enka.Network', elem: game === 'gs' ? 'hydro' : 'sr'}
  }
  if (['wiki', 'cons', 'talent', 'material'].includes(mode)) {
    const char = Character.get(input.id, game)
    if (mode === 'talent' || mode === 'cons') return CharTalent.render(mode, char)
    return {data: {...char.getData(), ...char.getData('weaponTypeName,elemName'), isSr: char.isSr},
      attr: char.getAttrList(), detail: char.getDetail(), imgs: char.getImgs(),
      ...(await import('./community-stats.mjs')).wikiStats(input), materials: char.getMaterials(), elem: char.elem,
      bodyClass: char.isSr ? 'sr-wiki' : ''}
  }
  const {profileView} = await import('./profile-view.mjs')
  const idxIsInput = input.index != null
  const data = await profileView(avatar, uid, mode, {dmgIdx: input.index ?? 0, idxIsInput, enemyLv: input.enemyLv})
  return {...data, changeProfile: input.changeText || false}
}


// Fixed TRSS Puppeteer's multipage viewport and 100px overlap.
async function captureNewsPages(page, container, bounds, output) {
  const pageHeight = 4000
  const num = Math.max(1, Math.round(bounds.height / pageHeight))
  const screenshot = {type: 'jpeg', quality: 90}
  const file = index => path.join(path.dirname(output), path.parse(output).name + '-' + index + '.jpg')
  if (num === 1) {
    await container.screenshot({...screenshot, path: file(1)})
    return num
  }
  const width = Math.ceil(bounds.width)
  await page.setViewportSize({width, height: pageHeight + 100})
  for (let index = 1; index <= num; index++) {
    if (index === num) {
      await page.setViewportSize({width, height: Math.floor(bounds.height) - pageHeight * (num - 1)})
    }
    if (index > 1) await page.evaluate(height => window.scrollBy(0, height), pageHeight)
    await page.screenshot({...screenshot, path: file(index)})
  }
  return num
}

export async function screenshot(input, avatar) {
  const {mode, uid, output, browserPath} = input
  const note = mode === 'note' && Object.hasOwn(noteTemplates, input.game)
  const sim = mode === 'simulation'
  const ledger = ['ledger','ledgerCount'].includes(mode) && ['gs','sr'].includes(input.game)
  const payment = mode === 'payLog'
  const uidList = mode === 'uidList'
  const newsTemplate = {recordLog:'html/gacha/gacha-log.html',recordAllLog:'html/gacha/gacha-all-log.html',recordCount:'html/gacha/log-count.html',growGS:'html/calculator/calculator-gs.html',growSR:'html/calculator/calculator-sr.html',deck:'html/deck/deck.html',deckList:'html/deckList/deckList.html',deckCard:'html/deckCard/deckCard.html',bangboo:'ZZZero/html/buddy/buddy.html',abyssOverview:'html/abyss/abyss.html',abyssFloor:'html/abyss/abyss-floor.html',theaterCombat:'html/abyss/combat.html',roleCard:'html/player/role-card.html',roleExplore:'html/player/role-explore.html',weaponList:'html/avatar/weapon.html',payLog:'html/payLog/payLog.html',blueprint:'html/blueprint/blueprint.html',accountStats:'html/admin/userAdmin.html',newsList:'html/mysNews-list/mysNews-list.html',newsArticle:'html/mysNews/mysNews.html'}[mode]
  const article = mode === 'newsArticle'
  const original = note || sim || ledger || uidList || Boolean(newsTemplate)
  if (!original && !Object.hasOwn(names, mode)) throw Error('未知模板')
  const data = original ? {...input.data} : await viewData(input, avatar)
  const calendarImages = new Map()
  if (mode === 'calendar') {
    for (const [url, filename] of Object.entries(input.calendarImages || {})) {
      if (URL.canParse(url) && fs.existsSync(filename)) {
        calendarImages.set(new URL(url).href, filename)
      }
    }
    const available = url => url && URL.canParse(url) && calendarImages.has(new URL(url).href)
    data.list = data.list.map(row => row.map(event => ({
      ...event,
      banner: available(event.banner) ? event.banner : '',
      icon: available(event.icon) ? event.icon : ''
    })))
  }
  if (mode === 'abyssOverview' || mode === 'abyssFloor') {
    const {RecordView} = await import('./record-view.mjs')
    const record = new RecordView(input)
    Object.assign(data,mode === 'abyssOverview' ? record.abyssData(data.report) : record.abyssFloorData(data.floor,data.index))
  }
  if (mode === 'theaterCombat') {
    for (const round of data.detail.rounds_data || []) {
      round.buffs ||= []
      round.choice_cards ||= []
      for (const avatar of round.avatars || []) {
        const char = Character.get(avatar.avatar_id || avatar.id || avatar.name, 'gs')
        avatar.face = char ? new URL(char.imgs.face.replace(/^\/+/,''),resUrl).href : ''
      }
    }
  }
  if (['roleCard','roleExplore','weaponList'].includes(mode)) {
    const {RecordView} = await import('./record-view.mjs')
    const records = new RecordView(input)
    const face = Character.get(data.index?.avatars?.[0]?.id || '刻晴','gs') || Character.get('刻晴','gs')
    records.avatar ||= new URL(face.imgs.face.replace(/^\/+/,''),resUrl).href
    const rendered = mode === 'weaponList' ? records.dealData(data.avatars)
      : mode === 'roleCard' ? records.roleCardData(data.index)
      : await records.roleExploreData([data.index,data.basicInfo || {}])
    Object.assign(data,rendered,{uid:input.uid,avatar:records.avatar,headImg:face.imgs.banner})
  }
  let originalArt
  if (['profile','weapon','dmg','artis'].includes(mode)) {
    const chosen = input.costumeSplash === false ? undefined : profileArt(avatar, resources, input)
    if (mode === 'artis') {
      data.splash = chosen || data.imgs?.splash
      originalArt = data.splash
    } else {
      data.data.costumeSplash = chosen || data.data.imgs?.splash
      originalArt = data.data.costumeSplash
    }
  }
  const filename = original ? path.join(genshinResources, newsTemplate || (uidList ? 'html/user/uid-list.html' : sim ? 'html/gacha/gacha-trial.html' : ledger ? 'html/ledger/ledger-' + (mode === 'ledgerCount' ? 'count-' : '') + input.game + '.html' : noteTemplates[input.game])) : path.join(templates, names[mode] + '.html')
  if (sim) {
    for (const row of data.list) {
      const item = (row.type === 'weapon' ? Weapon : Character).get(row.name,'gs')
      row.imgFile = item?.imgs?.gacha || ''
    }
    const five = data.list.filter(row=>row.star===5)
    if (five.length) {
      const last = five.at(-1)
      const item = (last.type === 'weapon' ? Weapon : Character).get(last.name,'gs')
      data.info = (item?.abbr || last.name) + '「' + last.num + '抽」' + (last.isBigUP ? '大保底' : '') + (last.isBing ? '定轨' : '')
    }
    if (data.bingWeapon) data.bingWeapon = Weapon.get(data.bingWeapon,'gs')?.abbr || data.bingWeapon
    if (data.poolRole) data.poolName = '角色池：' + (Character.get(data.poolRole,'gs')?.abbr || data.poolRole)
    data.headImg = Character.get('闲云','gs').getImgs().banner
  }
  if ((ledger || note) && input.game === 'sr') {
    const choices = ['希儿','白露','艾丝妲','布洛妮娅','姬子','卡芙卡','克拉拉','停云','佩拉','黑塔','希露瓦','银狼']
    data.icon = Character.get(choices[Math.floor(Math.random() * choices.length)], 'sr').getImgs().face
    data.headImg = Character.get('黑天鹅','sr').getImgs().banner
    for (const mission of data.expeditions || []) {
      mission.avatars = mission.avatars.map(url => {
        const id = String(url).match(/(?:^|[/_])(\d{4})(?:[_.]|$)/)?.[1]
        const face = id && Character.get(id, 'sr')?.getImgs()?.face
        return face ? new URL(face.replace(/^\/+/, ''), resUrl).href : '派遣头像'
      })
      if (mission.avatars.length === 1) mission.avatars.push('派遣头像')
    }
  }
  const scale = ({uidList:1,miaoAbyss:1.2,miaoTheater:1.2,miaoHard:1.2,communityCons:1.5,communityUsage:1.5,communityTeam:1.5,tarot:1.2,tarotTrade:1.2,blueprint:1,accountStats:1,newsList:1,newsArticle:1,calendar:1.1,settings:1.4,version:1.2,card:input.bg?.mode === 'left' ? 1.45 : 1.2,rank:1.4, artisList: 1.4, stats: 1.4, talentStats: 1.4, roster: 1.4, material: 1.4, today: 1.1, grow: 1.4, gachaStat: 1.4, gachaDetail: 1.4, pool: 1.4, artis: 1.6 / 1.1, help: 1.2, wiki: 1.4, talent: 1.1, cons: 1.1}[mode] || 1.6) * Math.max(0.5,Math.min(2,(input.renderScale || 100)/100))
  const pageData = {...data, _tpl_path: path.join(templates, "common", "tpl"), _res_path: resUrl, _miao_path: resUrl,
    _imgUrl: (img = '') => (img.startsWith('file:') || (mode === 'grow' && Object.hasOwn(input.newsImages || {}, img)))
      ? img : resUrl + img.replace(/^\/+/, ''),
    elemLayout: path.join(layout, 'elem.html'), defaultLayout: path.join(layout, 'default.html'),
    sys: {scale: `style=transform:scale(${scale})`},
    copyright: 'Created By MaiBot &amp; Miao-Plugin'}
  if (original) {
    const base = pathToFileURL(genshinResources + path.sep).href
    Object.assign(pageData, {_res_path: base, pluResPath: base, yzName: 'MaiBot', yzVersion: '',
      defaultLayout: path.join(genshinResources, 'html/layout/default.html'),
      genshinLayout: path.join(genshinResources, 'html/layout/genshin.html')})
  }
  let markup = template.defaults.loader(filename)
  if (mode === 'calendar') {
    markup = markup.replace("li.type === \"character\" && game === 'gs'", "li.type === \"character\" && game === 'gs' && li.face")
  }
  if (uidList) {
    for (const {key, uidList: rows} of data.uids) {
      if (key === 'zzz') continue
      for (const row of rows) {
        const knownFace = row.faceId && Character.get(row.faceId, key)
        const fallback = row.avatarId && Character.get(row.avatarId, key)
        const imgs = (knownFace || fallback)?.imgs || {}
        row.face = (imgs.face || '/common/item/face.webp').replace(/^\/+/, '')
        row.banner = (imgs.banner || `/meta-${key}/character/common/imgs/banner.webp`).replace(/^\/+/, '')
      }
    }
    if (!fs.existsSync(path.join(genshinResources, 'img/icon/check.webp'))) {
      // The upstream stylesheet references an icon absent from some pinned resource archives.
      markup = markup.replace("{{block 'css'}}", `{{block 'css'}}
        <style>.uid-list .game-li.active .game-inner:after {
          content: '✓'; background-image: none !important; text-align: center;
          color: #ece5d8; font: bold 24px/32px sans-serif;
        }</style>`)
    }
  }
  if (mode === 'recordLog' || mode === 'recordAllLog') {
    const game = input.game
    const banner = game === 'sr' ? '黑天鹅' : '闲云'
    Object.assign(pageData, {game, headImg: Character.get(banner, game)?.imgs?.banner})
    markup = markup.replace('{{_miao_path}}{{val.icon}}', '{{val.icon ? _imgUrl(val.icon) : ""}}')
    if (mode === 'recordAllLog') {
      markup = markup.replace('{{type}}', '{{log.type}}')
        .replace('{{firstTime}} ~ {{lastTime}}', '{{log.firstTime}} ~ {{log.lastTime}}')
        .replace("typeName == '角色'", "log.typeName == '角色'")
        .replace('{{pluResPath}}/StarRail', '{{pluResPath}}StarRail')
    }
  }
  if (mode === 'recordCount') {
    const game = input.game
    const banner = game === 'sr' ? '黑天鹅' : '闲云'
    Object.assign(pageData, {game, headImg: Character.get(banner, game)?.imgs?.banner})
    markup = markup.replace('{{_miao_path}}{{v.icon}}', '{{_imgUrl(v.icon)}}')
      .replace("{{block 'css'}}", `{{block 'css'}}
<style>
  .pool_box .name_box { min-width: 0; }
  .pool_box .title { min-width: 0; white-space: normal; overflow-wrap: anywhere; }
  .pool_box .label, .pool_box .date { flex: none; white-space: nowrap; }
  .pool_box .date { margin-left: 6px; }
</style>`)
  }
  if (mode === 'theaterCombat') {
    markup = markup.replace('{{_miao_path}}/meta-gs/character/{{avatar.name}}/imgs/face.webp','{{avatar.face}}')
  }
  if (mode === 'bangboo') {
    markup = markup.replace('{{pluResPath}}ZZZero/img/buddy/{{val.name}}.png','{{val.portrait}}')
    const known = new Set(fs.readdirSync(path.join(genshinResources,'ZZZero/img/buddy')))
    for (const buddy of pageData.list) {
      const name = buddy.name + '.png'
      buddy.portrait = known.has(name) ? new URL('ZZZero/img/buddy/'+name,pageData.pluResPath).href
        : Object.hasOwn(input.newsImages || {},buddy.icon) ? buddy.icon : new URL('ZZZero/img/other/fill.png',pageData.pluResPath).href
    }
  }
  if (mode === 'abyssOverview') markup = markup.replace('{{_miao_path}}/font/tttgbnumber.ttf','{{_res_path}}font/tttgbnumber.ttf')
  if (mode === 'roleCard') {
    markup = markup.replaceAll('https://q1.qlogo.cn/g?b=qq&s=0&nk={{user_id}}','{{avatar}}')
  }
  if (mode === 'roleExplore') {
    markup = markup.replace('src="{{_res_path}}img/other/{{val.name}}.png"','{{if val.badge}}src="{{val.badge}}"{{/if}}')
    const known = new Set(fs.readdirSync(path.join(genshinResources,'img/other')))
    for (const area of pageData.explor) {
      const name = area.name + '.png'
      area.badge = known.has(name) ? new URL('img/other/'+name,pageData._res_path).href : ''
    }
  }
  if (mode === 'accountStats') {
    markup = markup.replace('可用CK / 失效CK','有效 / 失效').replace('可用CK / 失效CK','有效 / 失效')
      .replace('用户CK+系统CK','当前机器人的个人凭据').replace('hoyoCount?.normal','hoyoCount?.total')
      .replace('{{count.last}}','{{publicPool.remaining}}')
      .replace(/{{set process = .*?}}/g,'').replace('type-{{uid.num<60 ? "0":"4"}}','type-0')
      .replace('{{mysCount.last}} / {{hoyoCount.last}}','待核验 {{mysCount.last}} / {{hoyoCount.last}}')
      .replace('(请求次数 / CK-Ltuid)','(核验状态 / 通行证)')
      .replace('{{uid.num>60 ? "×" : uid.num}}','{{uid.num}}')
      .replace(/<div class="uid-process"[^>]*><\/div>/g,'')
      .replace(/<div class="notice">[\s\S]*?<\/ul>/,`<div class="notice"><ul>
        <li>公共查询今日已用 {{publicPool.used}}，预计剩余 {{publicPool.remaining}}。今日重复查询同一 UID 通常不重复计次。</li>
        {{each publicPool.entries entry idx}}{{if idx < 60}}
        <li>{{entry.source}}授权 {{idx + 1}} · {{entry.status}} · 已用 {{entry.used}} / 剩余 {{entry.remaining}}</li>
        {{/if}}{{/each}}
        <li>#刷新用户统计 保留今日用量。#重置用户统计 清空本地用量。#删除失效用户 仅删除已确认失效的本人绑定。</li>
      </ul>`)
  }
  if (article) {
    markup = markup.replace(/<script\b[^>]*>[\s\S]*?<\/script>/g,'').replace(/<link[^>]*qrcode.min.js[^>]*>/g,'')
  }
  let chartProgram
  if (payment) {
    // Only execute the pinned template's chart program. Values cross as structured data.
    chartProgram = [...markup.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n')
      .replace(/JSON\.parse\(`{{@ (barData|pieData)}}`\)/g, 'window.paySeries.$1')
      .replace("'{{topData[0].value}}'", 'window.paySeries.total')
    if (!chartProgram || chartProgram.includes('{{')) throw Error('未知消费图表参数')
    markup = markup.replace(/<script\b[^>]*>[\s\S]*?<\/script>/g,'')
      .replace(/<link[^>]+rel="preload"[^>]+>/g,'')
    const banner = Character.get('闲云','gs').getImgs().banner
    pageData.headStyle = `<style>.head_box{background:url("${new URL(banner.replace(/^\/+/,''),resUrl).href}") center/cover}</style>`
  }
  if (ledger) {
    // Keep provider strings out of executable markup. Render the pinned chart code
    // with structured data transferred separately via Playwright.
    chartProgram = markup.match(/<script>([\s\S]*?)<\/script>/)[1].replace(
      /JSON\.parse\(`{{@ (group_by|color|primogemsMonth|pieData)}}`\)/g, 'window.ledgerSeries.$1')
    chartProgram = chartProgram.replace('`{{maxPrimogems.value}}`', 'window.ledgerSeries.maximum')
    if (chartProgram.includes('{{')) throw Error('未知札记图表参数')
    markup = markup.replace(/<script\b[^>]*>[\s\S]*?<\/script>/g,'').replace(/<link[^>]*g2plot.min.js[^>]*>/g,'')
    if (mode === 'ledgerCount' && data.group_by.length === 1) data.group_by = [...data.group_by, {num:'',action:''}]
    if (input.game === 'gs') data.headImg = Character.get('闲云','gs').getImgs().banner
    pageData.headImg = data.headImg
    pageData.group_by = data.group_by
  }
  const html = template.compile(markup,
    {filename, minimize: false, cache: false})(pageData)
  const directory = path.dirname(output)
  const source = path.join(directory, 'view.html')
  fs.writeFileSync(source, html)
  const browser = await chromium.launch({executablePath: browserPath, headless: true,
    env: {...process.env, XDG_CONFIG_HOME: directory, XDG_CACHE_HOME: directory},
    args: ['--allow-file-access-from-files', '--disable-dev-shm-usage',
      ...(process.getuid?.() === 0 ? ['--no-sandbox'] : [])]})
  try {
    const context = await browser.newContext({javaScriptEnabled: ledger || article || payment, viewport: {width: 1280, height: 960}})
    const page = await context.newPage()
    const missing = new Set()
    await page.route('**/*', async route => {
      const url = route.request().url()
      if (url === pathToFileURL(source).href || url.startsWith('data:')) return route.continue()
      if (input.galleryAsset && url === resUrl + input.galleryAsset) {
        return route.fulfill({body:Buffer.from(input.galleryPayload, 'base64'),
          contentType:'image/' + (input.galleryAsset.endsWith('.jpg') ? 'jpeg' : input.galleryAsset.split('.').at(-1))})
      }
      if ((newsTemplate || ['miaoAbyss','miaoHard','miaoTheater','tarot','tarotTrade','grow','rank'].includes(mode)) && Object.hasOwn(input.newsImages || {},url)) {
        return route.fulfill({path:input.newsImages[url]})
      }
      if (calendarImages.has(url)) {
        return route.fulfill({path:calendarImages.get(url)})
      }
      if (url.startsWith('file:')) {
        const local = fileURLToPath(url)
        if (fs.existsSync(local)) {
          const actual = fs.realpathSync(local)
          if (contains(resources, actual) || (original && contains(fs.realpathSync(genshinResources), actual))) return route.continue()
        } else if (!(article && local.replaceAll('\\','/').endsWith('/_nuxt/img/background.cd0a312.png')) && !(note && input.game === 'gs' && local === path.join(genshinResources,'html/dailyNote/items/bg.png'))) missing.add(path.relative(resources, local))
      }
      return route.abort()
    })
    await page.goto(pathToFileURL(source).href, {waitUntil: 'networkidle'})
    await page.evaluate(() => document.fonts.ready)
    if (article) {
      const library = fs.readFileSync(path.join(genshinResources,'script/qrcode.min.js'))
      if (createHash('sha256').update(library).digest('hex') !== genshinHashes['script/qrcode.min.js']) throw Error('二维码库版本不匹配')
      await page.addScriptTag({content:library.toString('utf8')})
      await page.evaluate(id => {new QRCode(document.getElementById('qrcode'),{text:'https://bbs.mihoyo.com/ys/article/'+id,
        width:130,height:130,correctLevel:QRCode.CorrectLevel.H})},data.data.post.post_id)
    }
    if (payment) {
      const name = 'html/payLog/echarts.min.js'
      const lib = fs.readFileSync(path.join(genshinResources,name))
      if (createHash('sha256').update(lib).digest('hex') !== genshinHashes[name]) throw Error('消费图表库版本不匹配')
      await page.evaluate(series => {window.paySeries = series}, {barData:data.barData, pieData:data.pieData,total:data.topData[0].value})
      await page.addScriptTag({content:lib.toString('utf8')})
      await page.addScriptTag({content:chartProgram})
      for (const id of ['chartContainer','chartContainer2']) await page.locator('#'+id+' svg').first().waitFor({timeout:3500})
    }
    if (ledger) {
      const scriptFile = path.join(genshinResources,'script/g2plot.min.js')
      const library = fs.readFileSync(scriptFile)
      if (createHash('sha256').update(library).digest('hex') !== genshinHashes['script/g2plot.min.js']) throw Error('图表库版本不匹配')
      await page.evaluate(series => {window.ledgerSeries = series}, {
        color:data.color,group_by:data.month_data?.group_by || [],pieData:data.pieData,primogemsMonth:data.primogemsMonth,maximum:data.maxPrimogems?.value})
      await page.addScriptTag({content:library.toString('utf8')})
      await page.addScriptTag({content:chartProgram})
      await page.locator('#chartContainer svg').first().waitFor({timeout:3500})
    }
    const container = await page.$('#container')
    if (!container) throw Error('面板模板未生成')
    if (missing.size) throw Error('缺少原版素材 ' + [...missing].slice(0, 5).join(', '))
    if (input.newsPages && ['newsList','newsArticle'].includes(mode)) {
      const size = await container.boundingBox()
      if (!size || size.height <= 0) throw Error('资讯模板没有可截图内容')
      const pageCount = await captureNewsPages(page, container, size, output)
      return {size, pageCount}
    }
    await container.screenshot({path: output, type: 'png'})
    return {size: await container.boundingBox(), originalArt}
  } finally {
    await browser.close()
  }
}
