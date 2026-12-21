# Asset and data licenses

| Asset or data | Current use | Source / terms |
|---|---|---|
| Fonts | System font stack in the UI. No webfont files are included with the campus assets. | The campus generator converts outlines from Windows `simkai.ttf` or fallback `msyhbd.ttc` into geometry for physical signs. Permission to redistribute those outlines needs review. |
| Icons | UI icons imported from lucide-vue-next; Element Plus may render its own component icons | See the installed packages' license files and THIRD_PARTY_NOTICES.md |
| Screenshots | No screenshot files are shipped in the frontend public directory | Development/evaluation captures, if made, are not product assets |
| Synthetic corpus and A2 questions | evaluation/questions.json, reports and synthetic source passages | Written for this project; synthetic only, no real student data; project MIT terms |
| School dictionary | backend/migrations/seeds/schools_v1.json | Source metadata names github:FitchCode/AllShoolData and an approximately 2019 MOE snapshot. No upstream license declaration was found; redistribution permission is unconfirmed and needs review |
| Photos and generated illustrations | None in the current shipped frontend assets | Previously used generated illustration/photo assets were removed; no external photos are included |
| Campus map data | Honghe and Xinghu models, preview renders and place index | Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), [ODbL](https://opendatacommons.org/licenses/odbl/1-0/). Input extracts in the local design archive are `footprints.json`, `b-site.json` and `xinghu-osm.json`. Keep the attribution with the map and exports. |
| Campus models and previews | Six gzip-compressed GLBs, five Cycles WebP renders and a [version manifest](frontend/public/assets/campus/manifest.json). [Place index](frontend/src/campus/places.json) contains public campus locations. | Derived from the project's two survey Blender files. [Export notes](tools/campus/README.md) identify sources, assumptions and outstanding checks. Project code licensing alone does not establish permission for redistribution of third-party signs, logos, school marks, imagery-derived data or the complete models. |

This inventory covers the assets identified in the current repository. It does not grant rights in upstream materials whose terms are unresolved.
