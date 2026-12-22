# F02-02 前端视觉对照与验证记录（Folio 轻玻璃壳层）

分支 `codex/folio-shell`。本文件记录**当前真实状态**：截图对照未完成，以下为代码层核对与自动化结果。

## 1. 对照 Folio-Glass-V2 的要点（代码层核对，未截图）

基准：`Folio-Prompts/参考预览/Folio-Glass-V2.html`。实现样式在 `frontend/src/styles/folio.css`。

| 要点 | 规格 | 实现 |
| --- | --- | --- |
| 左栏宽度 | 195–239px | `clamp(195px, 20vw, 239px)` |
| 侧栏底色 | `#EEF1F6` | 已用 `#eef1f6` |
| 深色主底 | `#1B1C1F` | `#1b1c1f` |
| Folio 衬线字标 | 约 29px | 29px |
| 顶栏 | 56px | 56px，实底 |
| 玻璃胶囊 | 圆角 20px、模糊约 11px | `blur(11px …)`，圆角与行高走 `--glass-r` / `--rowh` 变量 |
| 输入框 | 约 17px 圆角 | 17px |
| 唯一移动胶囊 | 高光随指针、按压微缩、松开归位、连点从当前位置转向 | `AppShell.vue` 的 `shift()`：先采样当前矩形再改目标；`shine()` / `is-pressed` |
| 正文实底 | 列表、阅读器不加毛玻璃 | 仅胶囊使用 `backdrop-filter` |
| 无障碍 | 减动效、关闭透明、键盘焦点、高对比 | `prefers-reduced-motion`、`prefers-contrast`、`forced-colors`、`data-glass="off"` 块；导航 ↑↓ 键 |

## 2. 偏差清单

1. 胶囊导航按本轮 IA 为 5 项（对话 / 知识库 / 任务 / 校园 / 设置）；今日 / 课表 / 记录 退到「更多」，未删除。
2. 右侧面板 5 个页签中，成果 / 修改对比 / 计划草稿只有占位文案；来源页签在有 `?citation=` 时才渲染 `SourceDrawer`。
3. 顶栏保留既有面包屑、示例库徽标、重置、搜索、通知、主题切换，元素多于 V2。
4. 项目模式（per_turn）本轮不能发送消息：页面只创建会话、保留草稿并提示，逐轮发送在后续阶段接入。
5. 壳层不再铺背景网格（`.shell-mesh`），与 V2 浅底实底一致，但既有 r3 测试断言已相应更新。

## 3. 自动化结果（已观测）

- `npm run typecheck`：通过，无报错。
- `npm test`（默认 5s 超时，本机高负载）：350 个中 340 通过、10 失败；失败为 9 个超时和 r3 的 R10 用例。
- `npx vitest run --testTimeout=60000`：350 个中 347 通过、3 失败：
  - `ImportPreview` 5001 行分页：60s 仍超时（单独运行可通过，负载相关）。
  - `h6-bm25` 性能门槛：中位数 177ms，要求 < 50ms（负载相关）。
  - `notifications` 路由断言：全量并发下期望 `/today`、实际 `/design`；单独运行该文件 11/11 通过，原因未定位。
- 受 IA 变化影响的既有断言已更新并通过：`nav.test.ts`、`h4-router-offline.test.ts`（39 → 41 条路由）、`r3-ia-shell-eval.test.ts`、`AcademicRulesPage.test.ts`。
- 新增测试：项目 API 宽松解析与降级、项目 store 三态与跨项目迟到响应不回写。

## 4. 未验项

- `npm run build`（vite build）**未运行**，无构建产物。
- 与 V2 的同视口截图对照：**未做**。
- 窄屏（≤1100px 面板改抽屉、≤860px 侧栏改抽屉）、键盘操作、减动效、关闭透明、高对比：**未在浏览器中实际验证**，仅有代码与样式块。
- 与 Delta 后端（`codex/0016-project`）联调：**未做**；接口按其代码与测试的契约编写。
- @ 选择器在真实候选数据下的表现：**未验**。
