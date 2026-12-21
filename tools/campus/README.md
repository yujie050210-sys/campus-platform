# 三维校园资源与更新

正式资源版本为 `survey-20261218-1`。在 [manifest.json](../../frontend/public/assets/campus/manifest.json) 查源工程、生成批次、模型、预览及地点目录的 SHA-256。[places.json](../../frontend/src/campus/places.json) 在应用中单独导入，搜索可先于 WebGL 使用。以下命令在项目根目录的 PowerShell 运行。

## 验证已发布资源

```powershell
node tools/campus/check.mjs frontend/public/assets/campus frontend/node_modules frontend/src/campus/places.json
```

实测环境为 Node 24.22.1 和 Three.js 0.178.0。检查脚本读取本地文件，核对摘要，调用 DecompressionStream 和 GLTFLoader 后检查顶点数、三角面、实体构件、地点、区域和浮标。另用 Raycaster 逐项核对 18 条视线的首个命中，包括四个商铺、地下商城、时光隧道两端、演奏厅及知津楼首页和入口。三食堂停车侧使用与 Blender 对照图一致的近裁剪，避免滋兰苑挡住立面。脚本不启动浏览器，实际绘制开销和面板遮挡需要在应用内另测。

## 从本地工程复建

已发布的 GLB、WebP 和地点目录足以供应用使用。导出还需要本机的设计归档和批次数据。若只取得开源代码且缺少这些输入，无法从压缩资源反推原始工程。

| 工程，位于 `design/campus-five/honghe/survey` | 相对项目根目录的批次目录 | 末帧 | 原网格 | 移除定位针及楼名 | 保留实体 |
| --- | --- | ---: | ---: | ---: | ---: |
| 红河校区-AB区-影像精修终版.blend | `tmp/recheck/round3/three/hh` | 2400 | 918 | 71 | 847 |
| 星湖校区-影像精修版.blend | `tmp/recheck/round3/two/xh` | 528 | 258 | 50 | 208 |

```powershell
# 在 tmp/campus-export26/<时间戳> 生成并自检，保留应用目录现状
& ./tools/campus/rebuild.ps1

# 确认后重新生成、验证、备份应用资源，最后替换并复验
& ./tools/campus/rebuild.ps1 -Publish
```

脚本默认使用 F:/blender.exe（实测 Blender 5.3.1 内置 NumPy）和 frontend/node_modules。可传入 `-Blender`、`-Honghe`、`-Xinghu`、`-Modules`。备用 Three.js 依赖在 tmp/zhijin/node_modules。所有 Blender 调用都采用独立后台进程、出厂启动和禁用自动执行模式。脚本打开正式文件后保持在原末帧，无保存工程操作。

若需从生成器重建批次，先备齐原项目的 `design/campus-five/honghe`、`tmp/zhijin/ready`、`tmp/zhijin/py` 与项目虚拟环境。以下命令在新的目录写入批次。原始建模过程使用 Windows 字形和本地 Python 依赖。不同字形或几何库版本可能导致批次不吻合，导出会停止。命令仅作上游复建说明，本轮核对使用上表已有批次。

```powershell
$savePath = $env:PYTHONPATH
$batch = "tmp/campus-export26/source-$(Get-Date -Format yyyyMMdd-HHmmss-fff)"
try {
    $env:PYTHONPATH = (Resolve-Path tmp/zhijin/py).Path
    & ./.venv/Scripts/python.exe design/campus-five/honghe/survey/prepare.py $batch tmp/zhijin/ready hh xh
    if ($LASTEXITCODE) { throw 'Batch generation failed' }
} finally {
    $env:PYTHONPATH = $savePath
}
& ./tools/campus/rebuild.ps1 -Honghe "$batch/hh" -Xinghu "$batch/xh"
```

[rebuild.ps1](rebuild.ps1) 先运行归档的 survey/check.py 校验楼梯、商铺、地下通道和两地批次，再以 [previews.py](previews.py) 输出 5 张 1920 × 1200 透明背景的 Cycles WebP，最后由 [export.py](export.py) 读取正式末帧并打包。批次文件按数值排序，检查连续编号、场景集合、原始顶点、面索引、每面材质及每个对象的可见性。定位针与可隐藏楼名以集合用途识别，红河第 100 批和星湖第 22 批都参与验证。保留门头、文字、窗体与路面。GLB 使用 Blender 自身的三角剖分和 BSDF 参数。

更新模型时，先同步新的工程和批次，审查脚本中的末帧、数量、选区、机位、预览与拾取断言，再调整导出版本和应用 URL 版本参数。正式构建后重新验收。旧原型的 pack.py 只匹配两位编号，bundle.cjs 将旧 GLB 内嵌到 viewer.js、xinghu.js、building.js。本轮逐份解包确认它们和各自的旧 GLB 字节一致。新应用不应加载这些脚本或旧的独立知津楼模型。

## 回滚

带 `-Publish` 的运行在本次目录的 before 保存上一份 campus 目录和 places.json。需要恢复时，从日志中的实际目录恢复整组资源与地点索引，恢复对应的版本参数并重建前端。若资产跨越不兼容的索引版本，校验脚本也应使用对应版本。

```powershell
$before = 'tmp/campus-export26/<本次时间戳>/before'
Copy-Item -Path "$before/campus/*" -Destination frontend/public/assets/campus
Copy-Item -LiteralPath "$before/places.json" -Destination frontend/src/campus/places.json
node tools/campus/check.mjs frontend/public/assets/campus frontend/node_modules frontend/src/campus/places.json
```

## 交互和性能

| 文件，后缀均为 .glb.gz | 用途 | 节点 | 三角面 | 压缩字节 |
| --- | --- | ---: | ---: | ---: |
| honghe | 红河 A、B 及两端通道 | 196 | 1,902,876 | 10,809,780 |
| xinghu | 星湖 | 133 | 594,503 | 4,133,172 |
| hha | 红河 A 远景 | 145 | 303,084 | 2,403,967 |
| hhb | 红河 B 远景 | 41 | 46,776 | 346,260 |
| xhl | 星湖远景 | 131 | 146,079 | 1,291,440 |
| zhijin | 知津楼全细节与周边简化地物 | 37 | 409,865 | 2,437,329 |

旧红河 1,180 个图元、1,873,214 个三角面、gzip 12,758,103 字节。旧星湖 395 个图元、553,200 个三角面、gzip 4,608,269 字节。旧知津楼 394 个图元、295,576 个三角面、gzip 2,475,697 字节。新模型每个节点只有一个图元。实际绘制次数随视锥、阴影和选中效果变化。

- 坐标统一使用米。地点目录保留 Blender 原坐标，Three 转换为 `[p.x, p.z, -p.y]`。红河与星湖各有本地原点和朝向。预览图的正交机位记录在 previews.py。
- 全量模型按区域、地点、金属度和粗糙度合并。保存线性颜色为 16 位归一化 RGBA，材质边界拆分顶点，渲染时使用平面着色。每个 Mesh 的 `userData.zone` 为 A、B、AB 或 X，有地点归属的网格在 `userData.place` 存原名。`userData.parts` 依次保存原网格名和三角面数量，累计可还原拾取的 faceIndex 所属构件。
- 区域远景按三角面积简化，保留地面、主要湖泊、栈桥等参照物。远景会省略部分小面、栏杆和文字，仅适合全景。入口和细节应切换至完整校园或对应的精细局部。红河两个区域的轻量文件不包含跨区通道。
- 源工程红河第 56 批的“屋面 · 防水层”和“天窗”位于 Three 坐标 z=526 至 562，超出 A 地块最远的 z=436.6。全量文件保留并标记 `userData.detached=true`，渲染时宜隐藏并排除拾取。轻量模型与预览不显示这两件。没有推断它们应当归属哪栋楼。
- 红河 75 个地点、星湖 49 个地点，分别允许显示 70、49 个浮标。蜜雪冰城、正新鸡排、瑞幸咖啡、文理商场和南门时光创客咖啡厅只保留搜索及实体，茶百道无可靠店位。星湖“小提琴岛”只有目录位置。其余 123 个地点有网格映射。B 端入口从连续地下通道的原三角面划分。知津楼 D405 保留检索别名，介绍只说明分区与阶梯，原模型的外窗示意不能用于室内定位。
- 105 项标有估算。其余地点也未经全域实测。星湖部分宿舍字母对应和后山路网、商户营业情况、红河探杏苑架空通行口归属仍需现场确认。位置不可作为实时 GPS、步行距离、无障碍路线或通行时间。

## 来源与署名

地图数据 © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)，适用 [ODbL](https://opendatacommons.org/licenses/odbl/1-0/)。底图摘录见原归档 footprints.json、b-site.json、xinghu-osm.json。GLB 与清单保留地图署名，应用的地图或来源说明也应提供可见署名。

原归档 `design/campus-five/honghe/survey/逐段核对.md` 记录了[红河 A 实拍](https://www.douyin.com/video/7663068801587531035)、[红河 B 实拍](https://www.douyin.com/video/7663424238572899635)、[星湖校方导览](https://www.cqwu.edu.cn/SITE_ATTACHE/2023_cqwu_edu_cn/2023-10-19/zQdg_1697730177622.jpg)及其他参考资料。本轮沿用已确认的模型，未重新审核原视频或测绘。地图、照片和卫星截图均未作为纹理发布。模型的店招和校园题字含系统字形轮廓，项目代码许可证不能代替对这些字形、标识、地图及模型再分发范围的核查。参见 [素材清单](../../ASSET_LICENSES.md)。

