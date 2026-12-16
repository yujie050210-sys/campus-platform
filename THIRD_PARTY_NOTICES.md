# Third-party notices

The repository includes or may distribute software under the licenses listed below. Each upstream license continues to govern its own package. This list is a locator, not a relicensing of third-party code. Consult the pinned package metadata and upstream license text before redistributing a built bundle.

## Direct backend requirements

| Package | License reported by installed package metadata / upstream |
|---|---|
| FastAPI, SQLAlchemy, Pydantic, pydantic-settings, python-docx, Alembic, Mako, openpyxl, et-xmlfile, redis, arq, hiredis, PyJWT, pdfminer.six, charset-normalizer | MIT |
| Uvicorn, pypdf, MarkupSafe, lxml, httpx | BSD-3-Clause |
| python-multipart, tzdata | Apache-2.0 |
| psycopg | LGPL-3.0-only |
| cryptography | Apache-2.0 OR BSD-3-Clause |
| Pillow | MIT-CMU |
| pypdfium2 | BSD-3-Clause and Apache-2.0; its PDFium components carry separate notices |
| pdfplumber | MIT |
| pytest | MIT |

backend/requirements.txt also pins transitive packages. Their license terms and notices remain applicable.

## Frontend

The following direct dependency licenses were read from the installed package metadata matching frontend/package-lock.json:

| Package | Version | License |
|---|---|---|
| dexie | 4.4.7 | Apache-2.0 |
| element-plus | 2.14.8 | MIT |
| lucide-vue-next | 0.468.0 | ISC |
| pdfjs-dist | 4.10.38 | Apache-2.0 |
| pinia | 2.3.1 | MIT |
| vue | 3.5.45 | MIT |
| vue-router | 4.6.4 | MIT |
| @types/node | 26.6.6 | MIT |
| @vitejs/plugin-vue | 5.2.4 | MIT |
| @vue/test-utils | 2.5.1 | MIT |
| fake-indexeddb | 6.2.8 | Apache-2.0 |
| happy-dom | 21.0.4 | MIT |
| typescript | 5.9.3 | Apache-2.0 |
| vite | 6.4.5 | MIT |
| vitest | 5.1.0 | MIT |
| vue-tsc | 2.2.12 | MIT |

Keep each package's distributed license text and copyright notices when redistributing it. The transitive npm graph has additional copyright holders and terms; the project MIT license does not replace them. PDF.js also distributes third-party font/CMap notices within pdfjs-dist.

## Data and visual material

The bundled school dictionary records github:FitchCode/AllShoolData (MOE ~2019 snapshot) as its source, but the upstream repository did not provide a license declaration when checked. Its redistribution terms are unresolved; see ASSET_LICENSES.md. The frozen A2 evaluation corpus and examples are synthetic project-authored data. No external photos or illustration files are included in the current frontend public assets; generated illustration and photo assets have been removed.
