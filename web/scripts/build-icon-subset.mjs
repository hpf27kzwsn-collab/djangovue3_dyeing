import {readFile, writeFile, mkdir, readdir} from 'node:fs/promises'
import {icons as tabler} from '@iconify-json/tabler'
import {icons as mdi} from '@iconify-json/mdi'

// Include explicit references and a small selection for the menu editor.
const names = new Set([
  'mdi:warehouse', 'mdi:barrel', 'mdi:paper-roll', 'mdi:texture',
  'tabler:temperature', 'tabler:scale', 'tabler:flask', 'tabler:barcode',
  'tabler:clock-hour-4', 'tabler:arrow-back-up', 'tabler:truck-delivery',
  'tabler:users', 'tabler:shirt', 'tabler:cylinder', 'tabler:color-swatch',
])
const src = new URL('../src/', import.meta.url)
for (const file of await readdir(src, {recursive:true})) {
  if (!/\.(vue|ts|json)$/.test(file) || file.endsWith('subset.json')) continue
  const code = await readFile(new URL(file.replaceAll('\\','/'),src),'utf8')
  for (const match of code.matchAll(/\b(?:tabler|mdi):[a-z0-9-]+/g)) names.add(match[0])
}
const subset = {}
for (const name of [...names].sort()) {
  const [prefix,key] = name.split(':')
  const source = prefix === 'tabler' ? tabler : mdi
  const icon = source.icons[key]
  if (!icon) throw Error('Use a canonical icon name: '+name)
  subset[name] = {width:source.width, height:source.height, ...icon}
}
await mkdir(new URL('icons/',src),{recursive:true})
await writeFile(new URL('icons/subset.json',src),JSON.stringify(subset,null,2)+'\n')
console.log('Offline icons:', names.size)
