# 毕业设计工作区

开题报告题目：基于检索增强生成与大语言模型的高校智慧校园知识服务平台设计与实现。

产品形态：面向重庆文理学院学生的「AI 学习与校园知识协作平台」。技术栈 Vue 3 + FastAPI，演示默认 SQLite，可通过 `DATABASE_URL` 切换到 MySQL 8；检索使用进程内向量索引，不依赖 Chroma 也能跑通全链路。

视觉方向：「今日学习 · 时刻表 V4」亮色 + 暗色场景——白蓝柔光舞台 / 近黑玻璃舞台、三栏窗口、站台/线路/票根/时刻表隐喻。颜色、字号、圆角与动效令牌统一收敛在 `frontend/src/styles/tokens.css`，壳层与 V4 组件在 `frontend/src/styles/v4.css`，Element Plus 浮层在 `frontend/src/styles/element.css`。

## 当前状态（2026-11-09）

- 分支：`feat/f1-frontend`；F1 两个增量已完成（`95f24bd..e61b463`），P1 后端接入已完成（工作区待提交）。本仓库只跟踪源码与文档；`.workbuddy/`、`.superpowers/`、`desktop/src-tauri/target/` 等本地缓存不入库。
- 学生端：今日学习、一周安排、课表、学习计划、计划详情、专注模式、学习资料（个人/校园）、AI 助手（校园问答含办事入口 / 个人资料 / 学习操作）、学习交流、学习记录、毕业自查、成长赛道（考研/竞赛/考证）、修改密码、隐私设置。
- 管理端：管理概览、知识文档、上传文档、文档详情、版本审核、构建任务、问答记录与详情、用户反馈、聊天举报、发言限制、**知识缺口**。
- F1 功能层：**知识库阅读器**（真实版本选择、引用预览 popover、版本差异卡、目录锚点）、**管理端知识缺口**（真实拒答聚合）、**选校对比**（仍为前端演示数据，含「演示模型」标注）。
- 校园办事已并入 AI 助手：独立页与导航项删除，`/services` 重定向到 `/assistant`；办事答案由《重庆文理学院校园办事指南（演示）》支撑。
- 后端：认证与会话、计划任务、专注与打卡、统计、双空间 RAG、受控 Agent、实时聊天（WebSocket）、知识治理、管理端、隐私导出与删除。
- 桌面：Tauri 2 轻量瘦身架构（零 Python Sidecar，内嵌静态前端 + 编译期远端 HTTPS API + Windows Credential Manager 双侧 CAS 凭据 + Rust 受限环回本机模型网关 + 托盘/后台通知/`Alt+Space`）。
- 前端验证：`vue-tsc` 类型检查通过；Vitest 15 个文件 / 32 个测试通过；`vite build` 成功；浏览器走查覆盖 525px / 390px 与亮/暗两套主题。

模块级完成度、验证记录与已知边界见 [实现状态与验证](docs/实现状态与验证.md)。**要接手继续开发、或答辩前复盘，先看 [交接文档](docs/交接文档.md)**——里面是现状、跑法、坑清单和没做完的事。

## F1 功能层（2026-11-09）

| 页面 | 路由 | 数据来源 | 状态 |
|---|---|---|---|
| 知识库阅读器 | `/library/:docId` | 后端 `GET /library/{id}?version=` | 完成；按适用性选版本，支持版本切换、引用 popover、结构化版本差异、目录锚点 |
| 选校对比 | `/track/compare` | `mock/reader.ts`（演示模型，复试线/报录比虚构） | 前端完成，保留「演示模型」标注 |
| 管理端知识缺口 | `/admin/knowledge-gaps` | 后端 `GET /admin/knowledge-gaps` | 完成；真实拒答聚合，`meta.role="admin"` |
| 知识库列表 | `/library` | 后端真实接口 | 资料卡已链到阅读器 |

实现记录：增量 1（壳层增强 + 毕业自查 + 成长赛道 + 校园办事）提交 `95f24bd..f502d0c`；增量 2（阅读器/对比/知识缺口前端）提交 `f502d0c..e61b463`；P1 把阅读器与知识缺口接真实后端。过程与裁决记录在 `.superpowers/sdd/2026-11-09-f1-*/progress.md`（本地工作区，不入库）。

## 目录

```text
毕业设计/
├── backend/
│   ├── app/
│   │   ├── auth/          # 认证、会话、CSRF、权限依赖、审计
│   │   ├── study/         # 计划、任务、专注状态机、打卡、统计
│   │   ├── rag/           # 解析、切分、向量、检索、抽取式作答
│   │   ├── knowledge/     # 文档治理、版本发布/下架、来源与授权
│   │   ├── conversations/ # 会话、提问、引用、反馈
│   │   ├── agent/         # WHITELIST 工具、草案预览与确认
│   │   ├── community/     # 聊天室、WebSocket Hub、举报与限制
│   │   ├── admin/         # 管理端聚合接口
│   │   ├── privacy/       # 数据导出与删除申请
│   │   ├── core/          # 配置、时钟、数据库、错误、幂等
│   │   └── db/            # 模型与演示数据播种
│   ├── data/              # 运行时生成：app.db、files/（不入库）
│   └── requirements.txt
├── desktop/               # Tauri 2 轻量桌面壳（Win11，零 Sidecar）
│   ├── src-tauri/         # Rust 壳、17 项最小权限、Credential Manager、本机环回网关、NSIS 卸载清理（target/ 不入库）
│   ├── sidecar/           # 旧 PyInstaller 入口（仅磁盘留档回滚参考，已移出构建链）
│   └── scripts/           # prepare-tauri-config 统一构建入口、生成图标、显式开发启动
├── frontend/
│   ├── src/
│   │   ├── api/           # 请求封装、类型
│   │   ├── components/    # 全局壳、V4/v3 组件、来源抽屉、Agent 预览
│   │   ├── mock/          # 演示数据：features.ts / reader.ts / demo.ts / store.ts
│   │   ├── router/        # 路由与角色守卫
│   │   ├── stores/        # 认证、专注、主题
│   │   ├── styles/        # 设计令牌、基础样式、V4/v3、Element 覆盖
│   │   └── views/         # 学生端、track/、admin/ 页面
│   ├── index.html
│   └── vite.config.ts
├── docs/
│   ├── superpowers/       # F1 两个增量的实施计划与设计 spec（绑定依据）
│   ├── 交接文档.md        # 接手/答辩先读
│   ├── 产品方案.md / 实施计划.md / 前端设计.md / RAG规范.md
│   ├── 实现状态与验证.md / 文档对齐与实现说明.md / 前端功能扩展说明.md
│   └── 动效设计规范.md / 动效体验审查.md / 开题报告_余杰.docx
├── tools/                 # 无依赖验收脚本：verify.mjs / theme-check.mjs / shot.mjs
└── README.md
```

## 运行方式

### 0. 环境

- Python 3.11+（本机验证于 3.13.14）
- Node.js 20+（本机验证于 22.22.2）

### 1. 后端

```bash
# 仓库根目录
python -m venv .venv
.venv/Scripts/pip install -r backend/requirements.txt   # Windows；macOS/Linux 用 .venv/bin/pip
cd backend
../.venv/Scripts/python -m uvicorn app.main:app --reload --port 8000
```

首次启动会自动建表并在空库写入演示数据（`[seed] 演示数据已写入`）。数据库文件在 `backend/data/app.db`，上传文件在 `backend/data/files/`。

### 2. 前端

开发模式（热更新，Vite 代理 `/api`、`/ws`、`/health` 到 8000）：

```bash
cd frontend
npm install
npm run dev        # http://127.0.0.1:5173
```

演示/交付模式（构建后由后端托管，单端口）：

```bash
cd frontend
npm run build      # 先跑 vue-tsc 类型检查，再 vite build
```

构建产物 `frontend/dist` 存在时，重启后端即可在 <http://127.0.0.1:8000> 访问完整站点，`/api/docs` 提供 OpenAPI 文档。

### 3. 演示账号

| 角色 | 账号 | 密码 | 说明 |
|---|---|---|---|
| 学生 | `2023001` | `student123456` | 人工智能学院 · 2023 级，命中 2023 版学籍规定 |
| 学生 | `2024002` | `student123456` | 经济管理学院 · 2024 级，命中 2024 修订版 |
| 管理员 | `admin` | `admin123456` | 仅管理端；不继承学生权限 |

### 4. 重置演示数据

```bash
cd backend
rm -f data/app.db data/app.db-wal data/app.db-shm
rm -f data/files/*
```

重启后端会重新播种。演示文档标题带「演示」标记，界面顶部常驻「演示模型」徽标，不冒充学校真实政策。

## 验证方式

### 前端自动化

```bash
cd frontend
npm run typecheck   # vue-tsc --noEmit
npm test            # Vitest：14 files / 26 tests
npm run build       # 类型检查 + 生产构建
```

### 前端浏览器走查（需先启动前后端）

```bash
# 仓库根目录
node tools/verify.mjs        # 键盘/触摸事件验收（需 5173）
node tools/theme-check.mjs   # 亮/暗主题核对
node tools/shot.mjs <url> <out.png> [--login=2023001] [--theme=dark] [--full] [--w=390] [--h=844]
```

F1 走查路径：

1. 学生登录 → `/library/1`：2023 级默认 v1、2024 级默认 v2；点版本按钮切换，确认出现「仅适用于 …」提示；点高亮段落，确认 popover 含来源 + 版本 + 生效日期；点「版本差异」看生效日期/适用年级/片段数；点目录锚点跳转章节。
2. `/track` 考研页 →「选校对比」→ `/track/compare`：3 列院校 + 「演示模型」标注（390px 自动换行）。
3. 学生访问 `/admin/knowledge-gaps` → 应跳 `/403`。
4. 管理员登录 → `/admin/knowledge-gaps`：真实聚合缺口，含被问/拒答/最近/建议。
5. 390px 与暗色主题下重复 1-4，确认无横向溢出、引用浮层贴底不遮挡关闭按钮。

### 后端健康检查

```bash
curl --noproxy '*' http://127.0.0.1:8000/health/live     # {"status":"ok", "model_calls":0}
curl --noproxy '*' http://127.0.0.1:8000/health/ready    # {"status":"ok","database":"up"}
```

`/health/live` 断言不调用模型，用于证明探活不产生外部调用。

### 关键路径手工核对

1. **多版本身份**：管理员登录 → 知识文档 → 《重庆文理学院本科生学籍管理规定》可见 v1（2023 级）与 v2（2024 级）同时「已发布」。用 `2023001` 问「每学期修读学分上限是多少？」答 30 学分并引 v1；用 `2024002` 问同一句答 32 学分并引 v2。
2. **证据门控**：用 `2024002` 问「休学最多可以申请多久？」应显示「未找到依据」。2024 修订版没有该条款，且 2023 版对该年级不可用——这是设计上的保守取舍，不是缺陷。
3. **引用可追溯**：AI 助手回答中的 `[n]` 点开后展开来源抽屉，含标题、发布单位、版本号、定位（章节/页码）与原文摘录；版本被下架后抽屉显示「已下架」且不再返回正文。
4. **版本治理闭环**：管理端上传 `.md/.pdf/.docx/.txt` → 构建成功后进入待审核 → 版本审核页核对片段与适用范围 → 发布。发布时可勾选替代旧版本；已被替代的旧版本转为「已下架」，历史引用仍指向旧版本。
5. **Agent 先草案后写入**：AI 助手切到「学习操作」，输入「帮我制定一个两周的操作系统复习计划，每天 60 分钟」，得到计划草案（含预览哈希与 10 分钟有效期），确认后才在「学习计划」出现新计划；重复确认不会重复建计划。
6. **专注状态机**：专注模式开始 → 暂停 → 继续 → 结束；刷新页面计时不丢；同一账号不能同时开两个活动会话。
7. **实时聊天**：两个浏览器窗口分别登录两个学生账号进入「学习交流」，消息实时到达；断网后重连按游标补齐历史，不重复展示；举报后消息保留占位提示。
8. **权限边界**：学生直接访问 `/api/v1/admin/overview` 返回 403；学生访问 `/admin/*` 页面跳 403；管理员访问学生接口同样被拒。

### 历史交付验证（2026-11-07，后端未变更）

- 管理端闭环脚本：40 项断言通过（上传→构建→审核→发布→检索→反馈→举报→禁言→权限边界）。
- 专注与 Agent 脚本：25 项断言通过（状态机、版本冲突、草案确认、幂等、隐私导出）。
- WebSocket 脚本：6 项断言通过（`sync.begin/end`、广播、`client_message_id` 幂等、无效会话握手拒绝）。

## 使用约定

- 业务契约以 `docs/实施计划.md` 为准，RAG 专项细节看 `docs/RAG规范.md`；两者冲突时以实施计划为准并在对齐文档中登记。F1 前端以 `docs/superpowers/plans/2026-11-09-f1-*.md` 与对应 spec 为准。
- 不提交 `backend/data/`、`frontend/dist/`、`node_modules/`、`.venv/`、`.workbuddy/`、`.superpowers/`、`desktop/src-tauri/target/`。
- 密钥放本地 `.env`，只提交无密钥的 `.env.example`；`MODEL_PROVIDER=mock` 时回答由抽取式生成，不产生外部模型调用。
- 报告只修改明确要求的内容，不擅自改题、改模板或覆盖当前稿。
- F1 阅读器与知识缺口已接真实后端；`frontend/src/mock/reader.ts` 只剩选校对比演示数据，不要再往里加阅读器/缺口假数据。

## 文档索引

| 文档 | 管什么 |
|---|---|
| [交接文档](docs/交接文档.md) | **先读**：现状、架构、进度、坑、运行、交接清单 |
| [实现状态与验证](docs/实现状态与验证.md) | 后端与首版前端功能清单 + 验证记录 + 已知边界 |
| [文档对齐与实现说明](docs/文档对齐与实现说明.md) | 文档冲突裁决与实现取舍记录 |
| [前端功能扩展说明](docs/前端功能扩展说明.md) | 假数据层组织与接后端改法 |
| [产品方案](docs/产品方案.md) / [实施计划](docs/实施计划.md) | 产品边界、需求与工程契约 |
| [前端设计](docs/前端设计.md) / [RAG规范](docs/RAG规范.md) | 路由/页面状态清单、检索与引用规范 |
| [动效设计规范](docs/动效设计规范.md) / [动效体验审查](docs/动效体验审查.md) | 动效令牌、逐页分镜、键盘/读屏与降级 |
| `docs/superpowers/plans/` + `specs/` | F1 两个增量的实施计划与绑定 spec |
| `desktop/README.md` | 轻量桌面架构、三模式构建/验收、存储迁移、卸载凭据清理与回滚 |
