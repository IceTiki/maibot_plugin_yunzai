import fs from 'node:fs'
import path from 'node:path'
import {readHelpFile, staticHelp} from './help-static.mjs'

const menu = JSON.parse(fs.readFileSync(new URL('./help-menu.json', import.meta.url)))
const defaultStyle = {
  fontColor: '#ceb78b', fontShadow: 'none', descColor: '#eee', descShadow: 'none',
  contBgColor: 'rgba(6, 21, 31, .5)', contBgBlur: 3, headerBgColor: 'rgba(6, 21, 31, .4)',
  rowBgColor1: 'rgba(6, 21, 31, .2)', rowBgColor2: 'rgba(6, 21, 31, .35)'
}

function approvedStyle(raw) {
  return Object.fromEntries(Object.keys(defaultStyle).flatMap(key => {
    const value = raw?.[key]
    if (key === 'contBgBlur') return Number.isFinite(value) && value >= 0 && value <= 10 ? [[key, value]] : []
    return typeof value === 'string' && value.length <= 100 && /^[#\w\s,.()%+-]+$/.test(value)
      && !/\burl\s*\(/i.test(value) ? [[key, value]] : []
  }))
}

export function helpView(input, resources) {
  const custom = staticHelp(resources, input.helpConfigPath)
  const overridden = new Set(input.helpOverrides || [])
  const option = key => overridden.has(key) ? input[key] : custom.helpCfg[key] ?? input[key]
  const theme = option('theme')
  const exclude = option('themeExclude')
  const requestedThemes = Array.isArray(theme) ? theme : []
  const excludedThemes = Array.isArray(exclude) ? exclude : ['default']
  const root = path.join(resources, 'help/theme')
  const choices = fs.readdirSync(root, {withFileTypes: true}).filter(entry =>
    entry.isDirectory() && fs.existsSync(path.join(root, entry.name, 'main.png')) &&
    (!requestedThemes.length || requestedThemes.includes(entry.name)) &&
    !excludedThemes.includes(entry.name))
  const name = choices[Math.floor(Math.random() * choices.length)]?.name || 'default'
  const dir = path.join(root, name)
  const base = '{{_res_path}}help/theme/'
  const folder = base + encodeURIComponent(name) + '/'
  const bg = fs.existsSync(path.join(dir,'bg.jpg')) ? folder + 'bg.jpg' : base + 'default/bg.jpg'
  const skin = readHelpFile(path.join(dir, 'config.json')).style ?? readHelpFile(path.join(dir, 'config.js')).style
  const cfg = {...defaultStyle, ...approvedStyle(custom.helpCfg), ...approvedStyle(skin)}
  const colCount = Math.min(5, Math.max(2, parseInt(option('colCount')) || 3))
  const colWidth = Math.min(500, Math.max(100, parseInt(option('colWidth')) || 265))
  const width = Math.max(800, Math.min(2500, colCount * colWidth + 30))
  const groups = Array.isArray(custom.helpList) ? custom.helpList : menu
  const helpGroup = groups.filter(group => typeof group?.group === 'string' && Array.isArray(group.list)
    && (!group.auth || (group.auth === 'master' && input.owner))).map(group => ({
    group: group.group, list: group.list.filter(item => typeof item?.title === 'string').map(item => {
      const icon = Number(item.icon)
      const index = icon - 1
      const css = icon ? `background-position:-${index % 10 * 50}px -${Math.floor(index / 10) * 50}px` : 'display:none'
      return {title: item.title, desc: typeof item.desc === 'string' ? item.desc : '', css}
    })
  }))
  const {title, subTitle} = custom.helpCfg
  return {element: 'default', helpCfg: {
    title: typeof title === 'string' && title || '喵喵帮助',
    subTitle: typeof subTitle === 'string' && subTitle || 'Yunzai-Bot & Miao-Plugin',
  },
    colCount, helpGroup, style: `<style>
      body{background-image:url("${bg}");width:${width}px}
      .container{background-image:url("${folder}main.png");width:${width}px}
      .help-table .td,.help-table .th{width:${100 / colCount}%}
      .help-title,.help-group{color:${cfg.fontColor};text-shadow:${cfg.fontShadow}}
      .help-desc{color:${cfg.descColor};text-shadow:${cfg.descShadow}}
      .cont-box{background:${cfg.contBgColor};backdrop-filter:${option('bgBlur') === false ? 'none' : `blur(${cfg.contBgBlur}px)`}}
      .help-group{background:${cfg.headerBgColor}}
      .help-table .tr:nth-child(odd){background:${cfg.rowBgColor1}}
      .help-table .tr:nth-child(even){background:${cfg.rowBgColor2}}</style>`}
}
