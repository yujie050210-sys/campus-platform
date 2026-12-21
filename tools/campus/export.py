"""Read the completed Blender scenes. Export self-contained Y-up, metre-scale glTF."""
from collections import defaultdict
from pathlib import Path
import gzip
import hashlib
import json
import re
import struct
import sys

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SURVEY = ROOT / 'design/campus-five/honghe/survey'
VERSION = 'survey-20261218-1'
ATTRIBUTION = 'Map data © OpenStreetMap contributors (ODbL) https://www.openstreetmap.org/copyright'
TUNNEL = 'A、B区地下通道'


def write_json(file, data):
    file.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf8', newline='\n')


def read_json(file):
    return json.loads(file.read_text(encoding='utf-8-sig'))


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def place_of(name, places):
    if name.startswith(('西大门', '西门 · ', '校名广场')):
        return '1号门 · 西门'
    if name.startswith('3号门'):
        return '3号门 · 北门'
    if name.startswith(('喷泉 · ', '湖心喷泉')):
        return '月湖'
    if name.startswith('观云湖 · ') and name.split(' · ')[-1] in (
            '折线栈桥', '木栏', '栏杆', '栏柱', '防滑板'):
        return '观云湖栈桥'
    if name.startswith('桃花岛 · ') and name.split(' · ')[-1] in (
            '桥面', '岸端接坡', '岛端接坡', '分缝', '栏柱', '柱帽', '桥墩', '白色桥栏'):
        return '桃花岛步行桥'
    return next((p for p in places if name.startswith(p)), None)


def values(items, field, length, dtype):
    buf = np.empty(len(items) * length, dtype=dtype)
    items.foreach_get(field, buf)
    return buf.reshape(len(items), length) if length > 1 else buf


def read_mesh(obj, batch_mesh):
    """Reject stale batches even when vertex/face counts have stayed the same."""
    mesh = obj.data
    vertices, polygons, colors = batch_mesh
    assert not obj.modifiers and obj.matrix_world.is_identity and not mesh.shape_keys, obj.name
    p = values(mesh.vertices, 'co', 3, 'f4')
    assert np.array_equal(p, np.asarray(vertices, dtype='f4')), obj.name
    starts = values(mesh.polygons, 'loop_start', 1, 'i4')
    sizes = np.fromiter(map(len, polygons), 'i4')
    assert np.array_equal(starts, np.cumsum(sizes) - sizes), obj.name
    loops = values(mesh.loops, 'vertex_index', 1, 'i4')
    assert np.array_equal(loops, np.fromiter((i for f in polygons for i in f), 'i4')), obj.name
    local_ids = values(mesh.polygons, 'material_index', 1, 'i4')
    materials = list(mesh.materials)
    names = [m.name for m in materials]
    assert [names[i] for i in local_ids] == colors, obj.name
    palette, types = [], []
    for m in materials:
        inputs = m.node_tree.nodes['Principled BSDF'].inputs
        assert not any(inputs[k].is_linked for k in ('Base Color', 'Metallic', 'Roughness'))
        rgb = list(inputs['Base Color'].default_value)
        assert rgb[3] == 1 and inputs['Alpha'].default_value == 1
        palette.append(rgb)
        types.append(tuple(round(inputs[k].default_value, 5) for k in ('Metallic', 'Roughness')))
    # Use Blender's tessellation, including the non-convex polygons and shop lettering.
    mesh.calc_loop_triangles()
    faces = values(mesh.loop_triangles, 'vertices', 3, 'i4')
    ids = local_ids[values(mesh.loop_triangles, 'polygon_index', 1, 'i4')]
    assert len(faces) == sum(sizes - 2), obj.name
    p = p[:, [0, 2, 1]]
    p[:, 2] *= -1
    return p, faces, ids, np.rint(np.array(palette) * 65535).astype('<u2'), types


class Model:
    def __init__(self, key):
        self.key = key
        self.groups = defaultdict(list)

    def add(self, place, zone, pbr, name, positions, faces, ids, palette):
        # Split vertices at colour boundaries. Never assign a shared vertex the last face's colour.
        pairs = faces.astype('i8') + ids[:, None].astype('i8') * len(positions)
        unique, indices = np.unique(pairs, return_inverse=True)
        pos = positions[unique % len(positions)]
        col = palette[unique // len(positions)]
        self.groups[zone, place, pbr].append((name, pos, col, indices.reshape(-1, 3)))

    def save(self, dest):
        doc = dict(asset=dict(version='2.0', generator='CQWU ' + VERSION, copyright=ATTRIBUTION),
                   scene=0, scenes=[dict(nodes=[])], nodes=[], meshes=[], accessors=[],
                   bufferViews=[], materials=[])
        raw = bytearray()

        def access(array, kind, ct, **extra):
            arr = np.ascontiguousarray(array)
            view = len(doc['bufferViews'])
            doc['bufferViews'].append(dict(buffer=0, byteOffset=len(raw), byteLength=arr.nbytes,
                                            target=34963 if kind == 'SCALAR' else 34962))
            raw.extend(arr.tobytes())
            raw.extend(bytes(-len(raw) % 4))
            doc['accessors'].append(dict(bufferView=view, componentType=ct, type=kind, count=len(arr), **extra))
            return len(doc['accessors']) - 1

        materials = {}
        total = 0
        vertices = 0
        for (zone, place, pbr), parts in self.groups.items():
            if pbr not in materials:
                materials[pbr] = len(materials)
                doc['materials'].append(dict(doubleSided=True, pbrMetallicRoughness=dict(
                    metallicFactor=pbr[0], roughnessFactor=pbr[1])))
            # One glTF primitive per node so GLTFLoader puts extras on the raycast Mesh.
            offsets = np.cumsum([0] + [len(x[1]) for x in parts])
            pos = np.concatenate([x[1] for x in parts])
            col = np.concatenate([x[2] for x in parts])
            idx = np.concatenate([x[3] + off for off, x in zip(offsets, parts)]).ravel()
            assert idx.max() < len(pos) and idx.min() >= 0 and np.isfinite(pos).all()
            indices = access(idx.astype('<u2' if len(pos) <= 65535 else '<u4'),
                             'SCALAR', 5123 if len(pos) <= 65535 else 5125)
            attrs = dict(POSITION=access(pos, 'VEC3', 5126, min=pos.min(0).tolist(), max=pos.max(0).tolist()),
                         COLOR_0=access(col, 'VEC4', 5123, normalized=True))
            primitive = dict(attributes=attrs, indices=indices, material=materials[pbr])
            info = dict(zone=zone, parts=[[n, len(f)] for n, _, _, f in parts])
            if place == '__detached__':
                info['detached'] = True
            elif place:
                info['place'] = place
            label = (place or zone + '场地') + '-' + str(materials[pbr])
            n = len(doc['nodes'])
            doc['nodes'].append(dict(name=label, mesh=n, extras=info))
            doc['meshes'].append(dict(primitives=[primitive]))
            doc['scenes'][0]['nodes'].append(n)
            total += len(idx) // 3
            vertices += len(pos)
        doc['buffers'] = [dict(byteLength=len(raw))]
        header = json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode()
        header += b' ' * (-len(header) % 4)
        glb = struct.pack('<4sIIII', b'glTF', 2, 28+len(header)+len(raw), len(header), 0x4e4f534a)
        glb += header + struct.pack('<II', len(raw), 0x004e4942) + raw
        file = dest / (self.key + '.glb.gz')
        file.write_bytes(gzip.compress(glb, compresslevel=6, mtime=0))
        assert gzip.decompress(file.read_bytes()) == glb
        names = {place for _, place, _ in self.groups if place and place != '__detached__'}
        report = dict(nodes=len(doc['nodes']), vertices=vertices, triangles=total,
                      mappedPlaces=len(names), glbBytes=len(glb), gzipBytes=file.stat().st_size,
                      sha256=digest(file))
        print(self.key, report, flush=True)
        return report


def add_parts(models, obj, zone, place, data):
    pos, faces, ids, palette, types = data
    points = pos[faces]
    # Split only along original triangle boundaries. B ramp and portal start around y=336.
    portal_b = points[:, :, 2].mean(axis=1) < -335 if place == TUNNEL else None
    # Overview omits very small details. Keep the terrain, paving and above-ground silhouettes.
    edge1 = points[:, 1] - points[:, 0]
    edge2 = points[:, 2] - points[:, 0]
    large = np.linalg.norm(np.cross(edge1, edge2), axis=1) >= .85
    if place is None or place in ('卫星湖', '月湖', '观云湖', '九曲桥', '桃花岛', '桃花岛步行桥'):
        large[:] = True
    for pbr in dict.fromkeys(types):
        mask = np.array([pair == pbr for pair in types])[ids]
        selections = [(place, mask)] if portal_b is None else [
            (TUNNEL, mask & ~portal_b), ('B区地道口', mask & portal_b)]
        for title, which in selections:
            if not which.any():
                continue

            def emit(target, subset):
                if subset.any():
                    models[target].add(title, zone, pbr, obj.name, pos, faces[subset], ids[subset], palette)

            emit('xinghu' if zone == 'X' else 'honghe', which)
            if title == '__detached__':
                continue
            if zone in ('A', 'B', 'X'):
                emit({'A': 'hha', 'B': 'hhb', 'X': 'xhl'}[zone], which & large)
            if zone == 'A':
                if title == '知津楼':
                    emit('zhijin', which)
                elif title in (None, '知膳楼', '映梅苑', '博爱校医室', '安全管理处', '学生事务服务中心',
                               '学海广场', '钟塔', '博文馆', '月湖', '九曲桥', '润菊苑', '话竹苑'):
                    emit('zhijin', which & large)


def export(key, source, batch, dest, expected, report):
    bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    objects = {obj.name for obj in scene.objects if obj.type == 'MESH'}
    assert (scene.frame_end, len(objects)) == expected and scene.frame_current == scene.frame_end
    assert sorted(m.frame for m in scene.timeline_markers) == list(range(1, scene.frame_end, 24))
    places = read_json(batch / 'places.json')
    names = sorted((p['name'] for p in places), key=len, reverse=True)
    zones = {p['name']: p['zone'] for p in places}
    models = {k: Model(k) for k in (['xhl', 'xinghu'] if key == 'xinghu'
                                   else ['hha', 'hhb', 'zhijin', 'honghe'])}
    paths = sorted((p for p in batch.glob('*.json') if p.stem.isdigit()), key=lambda p: int(p.stem))
    assert [int(p.stem) for p in paths] == list(range(1, expected[0] // 24 + 1))
    assert len(paths) == int((batch / 'done.txt').read_text())
    seen = set()
    triangles = 0
    batch_hash = hashlib.sha256()
    labels = {'标注 · ' + p['name'] for p in places if not p.get('noPin')}
    for step, path in enumerate(paths, 1):
        spec = read_json(path)
        batch_hash.update(path.read_bytes())
        zone = spec['zone']
        col = scene.collection.children[spec['name']]
        assert int(col.name.split()[0]) == step
        assert len(col.objects) == len(spec['mesh'])
        if zone == 'labels':
            assert '中文楼名' in col.name and step == len(paths)
            assert set(spec['mesh']) == labels | {'定位针'}
        else:
            assert zone in ('A', 'B', 'AB', 'X') and step < len(paths)
        for obj, (name, geometry) in zip(col.objects, spec['mesh'].items()):
            assert not obj.hide_render and not obj.hide_viewport and obj.name not in seen
            assert obj.name == name or re.fullmatch(re.escape(name) + r'\.\d+', obj.name), (obj.name, name)
            seen.add(obj.name)
            data = read_mesh(obj, geometry)
            if zone == 'labels':
                continue
            triangles += len(data[1])
            place = place_of(name, names)
            if place:
                assert zones[place] == zone, (obj.name, zone, place)
            if key == 'honghe' and step == 56 and name in ('屋面 · 防水层', '天窗'):
                assert data[0][:, 2].min() >= 526
                place = '__detached__'
            add_parts(models, obj, zone, place, data)
    assert seen == objects
    mapped = {p for _, p, _ in models[key].groups if p and p != '__detached__'}
    assert set(names) - mapped == ({'小提琴岛'} if key == 'xinghu' else set()), set(names) - mapped
    report['sources'][key] = dict(source=source.name, sha256=digest(source),
                                  batchesSha256=batch_hash.hexdigest(), frame=scene.frame_end,
                                  steps=len(paths), meshes=len(objects), places=len(names),
                                  excludedMeshes=len(labels) + 1, pins=len(labels),
                                  pointOnly=sorted(set(names) - mapped))
    for target, model in models.items():
        report['models'][target] = model.save(dest)
    assert triangles == report['models'][key]['triangles']
    assert digest(source) == report['sources'][key]['sha256']
    return places


def run():
    assert bpy.app.background and __debug__, 'Background Blender with Python assertions required'
    dest, hh, xh = [Path(p).resolve() for p in sys.argv[sys.argv.index('--') + 1:]]
    dest.mkdir(parents=True, exist_ok=True)
    report = dict(version=VERSION, attribution=ATTRIBUTION, blender=bpy.app.version_string,
                  sources={}, models={}, previews={})
    places = export('honghe', SURVEY / '红河校区-AB区-影像精修终版.blend', hh, dest, (2400, 918), report)
    places += export('xinghu', SURVEY / '星湖校区-影像精修版.blend', xh, dest, (528, 258), report)
    assert len(places) == len({p['name'] for p in places}) == 124
    assert [report['sources'][k]['pins'] for k in ('honghe', 'xinghu')] == [70, 49]
    # Keep room search aliases separate from the description published in the app.
    zhijin = next(p for p in places if p['name'] == '知津楼')
    zhijin['note'] = 'A 至 E 区，学海广场一侧有通往二层门厅的大阶梯。'
    write_json(dest / 'places.json', places)
    report['placesSha256'] = digest(dest / 'places.json')
    for name in ('a', 'b', 'honghe', 'xinghu', 'zhijin'):
        report['previews'][name] = digest(dest / (name + '.webp'))
    write_json(dest / 'manifest.json', report)


if __name__ == '__main__':
    run()

