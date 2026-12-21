/** Read back the packed assets via the same GLTFLoader and gzip stream as the app. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

const [folder, modules = 'frontend/node_modules', index = join(folder, 'places.json')] = process.argv.slice(2)
const { GLTFLoader } = await import(pathToFileURL(resolve(modules, 'three/examples/jsm/loaders/GLTFLoader.js')))
const { Vector3, Raycaster } = await import(pathToFileURL(resolve(modules, 'three/build/three.module.js')))
// Camera targets and eye offsets in exported Y-up metres. Verify frontmost hits, including shop signs.
const shots = {
  honghe: [
    ['知津楼', [34, 6, -90], [125, 39, 19]],
    ['恪勤楼', [-69, 8, 214], [150, 53, -31]],
    ['知膳楼', [-189, 3, -65], [-136, 49, 25]],
    ['地下商城入口', [-191, 0, -50], [-78, 112, 117]],
    ['A、B区地下通道', [516, -1, -272], [-15, 7, 20]],
    ['B区地道口', [547, 0, -336], [0, 10, -31]],
    ['正新鸡排', [-331.46, 2.91, 1.96], [-16, 5, -1]],
    ['蜜雪冰城', [-331.46, 2.91, -7.86], [-16, 5, -1]],
    ['瑞幸咖啡', [-323.9, 2.91, -14.43], [-10, 133, -380]],
    ['文理商场', [-308.7, 2.91, -14.43], [-10, 133, -380]],
    ['观云湖栈桥', [665, 1, -425], [170, 155, 340]],
    ['知味苑', [875, 6, -516], [160, 121, 427]],
    ['7号门 · 北门', [549, 5, -464], [-295, 110, -66]],
    ['三食堂', [-289, 5, 21], [380, 99, 32], 12],
  ],
  zhijin: [['知津楼', [0, 10, -84], [1240, 550, 270]]],
  xinghu: [
    ['星湖演奏厅', [-608, 5, 180], [95, 77, 310]],
    ['星湖中琴房', [-565, 5, 103], [-129, 102, 312]],
    ['桃花岛步行桥', [91, 2, 77], [53, 182, 210]],
  ],
}
const file = name => readFile(join(folder, name))
const sha = data => createHash('sha256').update(data).digest('hex')
// Windows Git installations may normalize text files to CRLF on checkout.
const places = (await readFile(index, 'utf8')).replaceAll('\r\n', '\n')
const manifest = JSON.parse(await file('manifest.json'))
assert.equal(sha(places), manifest.placesSha256)
const catalog = JSON.parse(places)
const zhijin = catalog.find(p => p.name === '知津楼')
assert(zhijin.alias.includes('D405') && !/示例|D405/.test(zhijin.note))
const zones = new Map(catalog.map(p => [p.name, p.zone]))
assert.equal(zones.size, 124)
assert.equal(catalog.filter(p => !p.noPin).length, 119)
for (const [name, digest] of Object.entries(manifest.previews)) {
  const buf = await file(name + '.webp')
  assert.equal(buf.toString('ascii', 8, 12), 'WEBP')
  assert.equal(sha(buf), digest)
}
const loader = new GLTFLoader()
for (const [name, expected] of Object.entries(manifest.models)) {
  const bytes = await file(name + '.glb.gz')
  assert.equal(sha(bytes), expected.sha256)
  const ds = new DecompressionStream('gzip')
  const buffer = await new Response(new Blob([bytes]).stream().pipeThrough(ds)).arrayBuffer()
  assert.equal(buffer.byteLength, expected.glbBytes)
  const { scene, animations, cameras } = await loader.parseAsync(buffer, '')
  assert.equal(animations.length + cameras.length, 0)
  const locations = new Set()
  const parts = new Set()
  let vertices = 0, triangles = 0
  for (const o of scene.children) {
    assert(o.isMesh && !o.children.length)
    const { geometry: g, userData: data } = o
    if (data.place) {
      assert.equal(zones.get(data.place), data.zone)
      locations.add(data.place)
    }
    assert.equal(data.parts.reduce((s, [, count]) => s + count, 0), g.index.count / 3)
    for (const [part] of data.parts) {
      assert(!/^(标注 · |定位针)/.test(part))
      parts.add(part)
    }
    assert.equal(g.attributes.color.count, g.attributes.position.count)
    assert(g.attributes.color.normalized && o.material.vertexColors)
    vertices += g.attributes.position.count
    triangles += g.index.count / 3
  }
  assert.deepEqual([scene.children.length, vertices, triangles, locations.size],
    [expected.nodes, expected.vertices, expected.triangles, expected.mappedPlaces])
  const source = manifest.sources[name]
  if (source) assert.equal(parts.size, source.meshes - source.excludedMeshes)
  for (const [place, center, delta, cut] of shots[name] ?? []) {
    const origin = new Vector3(...center).add(new Vector3(...delta))
    const ray = new Raycaster(origin, new Vector3(...delta).normalize().negate())
    if (cut) ray.near = Math.hypot(...delta) - cut
    const [first] = ray.intersectObjects(scene.children)
    assert.equal(first?.object.userData.place, place)
  }
  if (name === 'honghe') {
    for (const part of ['A、B区地下通道 · 发光字', '知津楼 · 学海广场 · 二层大阶梯',
      '知膳楼 · 侧门', '地下商城入口 · 下行坡道', '观云湖 · 木栏', '西大门 · 人行摆闸',
      ...['文理商场', '瑞幸咖啡', '正新鸡排', '蜜雪冰城'].map(shop => shop + ' · 店名')]) assert(parts.has(part), part)
    assert(scene.children.some(o => o.userData.detached))
  }
  if (name === 'xinghu') {
    for (const part of ['星湖演奏厅 · 正门', '桃花岛 · 桥面', '星湖风雨球场 · 钢梁']) assert(parts.has(part), part)
  }
  console.log(name, scene.children.length, 'meshes,', triangles, 'triangles,', locations.size, 'places,', parts.size, 'parts')
}
