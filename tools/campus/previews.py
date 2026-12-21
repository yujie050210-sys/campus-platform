"""Render transparent fallback frames with the source project's Cycles lighting."""
import sys
from pathlib import Path

import bpy
from mathutils import Vector

# Original Blender axes: target, eye offset, orthographic width in metres.
VIEWS = {
    'honghe': ((331, 111, 9), (325, -1450, 1345), 1960),
    'a': ((0, -46, 8), (220, -1120, 943), 1145),
    'b': ((848, 456, 8), (130, -860, 711), 727),
    'zhijin': ((0, 84, 10), (1240, -270, 550), 222),
    'xinghu': ((5, 12, 5), (170, -1200, 1030), 1550),
}


def preview(source, views, dest):
    bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    assert scene.frame_current == scene.frame_end
    marker_sets = [c for c in scene.collection.children if '中文楼名' in c.name]
    assert len(marker_sets) == 1
    marker_sets[0].hide_render = True
    # Two source roof parts in batch 56 sit beyond the campus boundary, detached from buildings.
    for o in scene.objects:
        if o.name in ('屋面 · 防水层', '天窗') and min(-v.co.y for v in o.data.vertices) >= 526:
            o.visible_camera = False
    scene.render.threads_mode = 'FIXED'
    scene.render.threads = 6
    scene.cycles.use_denoising = True
    scene.cycles.max_bounces = 3
    scene.cycles.samples = 6
    scene.render.film_transparent = True
    scene.render.resolution_x = 1920
    scene.render.resolution_y = 1200
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'WEBP'
    scene.render.image_settings.color_mode = 'RGBA'
    scene.render.image_settings.quality = 92
    cam = scene.camera
    cam.data.type = 'ORTHO'
    cam.data.clip_start = .1
    cam.data.clip_end = 5000
    for name in views:
        at, eye, width = VIEWS[name]
        cam.location = Vector(at) + Vector(eye)
        cam.rotation_euler = (-Vector(eye)).to_track_quat('-Z', 'Y').to_euler()
        cam.data.ortho_scale = width
        scene.render.filepath = str(dest / (name + '.webp'))
        bpy.ops.render.render(write_still=True)


if __name__ == '__main__':
    assert bpy.app.background
    dest = Path(sys.argv[sys.argv.index('--') + 1]).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    survey = Path(__file__).resolve().parents[2] / 'design/campus-five/honghe/survey'
    preview(survey / '红河校区-AB区-影像精修终版.blend', ['a', 'b', 'honghe', 'zhijin'], dest)
    preview(survey / '星湖校区-影像精修版.blend', ['xinghu'], dest)


