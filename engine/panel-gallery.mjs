import fs from 'node:fs'
import path from 'node:path'
import CharImg from './runtime/models/character/CharImg.js'
import ProfileAvatar from './runtime/models/avatar/ProfileAvatar.js'

function inside(root, filename) {
  const relative = path.relative(root, filename)
  return relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative)
}

function localImage(resources, asset) {
  if (asset.startsWith('file:')) return null
  const folder = path.dirname(asset)
  const name = decodeURIComponent(path.basename(asset))
  try {
    const requested = path.join(resources, folder, name)
    const actual = fs.realpathSync(requested)
    if (!inside(resources, requested) || !inside(resources, actual) || !fs.statSync(actual).isFile()) return null
    return path.relative(resources, requested).split(path.sep)
      .map(part => encodeURIComponent(part).replace(/[()']/g, char => '%' + char.charCodeAt(0).toString(16)))
      .join('/')
  } catch (error) {
    if (['ENOENT', 'EACCES', 'EPERM', 'ENOTDIR', 'ELOOP'].includes(error.code)) return null
    throw error
  }
}

export function profileArt(profile, resources, input, random = Math.random) {
  const {galleryAsset, galleryCount, galleryFallback, proShareProfileImg,
    panelGallerySources = ['profile'], panelGalleryHidden = []} = input
  const sources = panelGallerySources.map(source => path.resolve(resources, source))
    .filter(source => inside(resources, source))
  const hidden = new Set(panelGalleryHidden)
  return ProfileAvatar.getCostumeSplash(profile, profile.game, (name, tier) => {
    const collect = character => [...new Set(CharImg.getProfileImgPool(character, tier === 'super', sources, false)
      .map(asset => localImage(resources, asset))
      .filter(asset => asset && !hidden.has(decodeURIComponent(asset))))]
    // Python has already picked one upload uniformly. Weight it by the number
    // of uploaded images so every member of the merged tier is equally likely.
    const uploads = tier === 'normal' && galleryAsset && Number.isSafeInteger(galleryCount) && galleryCount > 0
      ? galleryCount : 0
    let installed = collect(name)
    let uploadCount = galleryFallback ? 0 : uploads
    if (!installed.length && !uploadCount && proShareProfileImg && name.endsWith('Pro')) {
      installed = collect(name.slice(0, -3))
      uploadCount = galleryFallback ? uploads : 0
    }
    const total = installed.length + uploadCount
    if (!total) return null
    return installed[Math.floor(random() * total)] || galleryAsset
  })
}
