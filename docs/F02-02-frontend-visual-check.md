# F02-02 前端视觉对照与验证记录（Folio 轻玻璃壳层）

分支 `codex/folio-shell`。截图对照未完成，以下为代码层核对与自动化结果。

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

## 3. P1 修复（agy 复查）：候选归属不漏英文

- `api/projects.ts`：新增 `SCOPE_LABELS` 与 `formatScopeLabel`（personal → 个人资料、campus → 校园资料、project → 当前项目、未知 → 其他）。`parseContextOption` 的归属改为显式 owner / owner_label / scope_label / project_name 优先，缺省时用 `formatScopeLabel(scope)`。
- 渲染层新增 `formatOwnerLabel`：纯英文键翻译（未知 → 其他），已格式化的中文标签与项目名原样显示。`ContextPicker.vue`（标签与候选列表）和 `AppShell.vue`（右侧面板）都改用它，空值回退「当前项目」，空归属不再多出「·」。
- 与派工的差异：派工原文让渲染层调用 `formatScopeLabel(owner)`。解析层改完后已返回中文，那样会把中文再映射成「其他」，所以渲染层用 `formatOwnerLabel`。
- `stores/projects.ts` 的 `toItem` 持久化未改：旧 localStorage 里的英文值由渲染层翻译。
- 测试：`api/__tests__/projects.test.ts` 断言改为中文，并覆盖 scope=project、显式 owner 优先、未知 scope → 其他、渲染层格式化。

## 4. 自动化结果（已观测）

最后一轮（18:27，本机 load 7.0）：

- `npm run typecheck`：通过（退出码 0）。
- `npm test`：351 个中 350 通过、1 失败（退出码 1）。唯一失败是 `r3-ia-shell-eval.test.ts` 的 R10 用例：期望「本地缓存」，实际「— 周统计暂不可用」。
- `npm run build`：成功（退出码 0，`✓ built in 5.57s`），只有既有的 chunk 体积警告。

R10 的情况：

- 本分支全量 4 轮中失败 3 轮；单独跑该文件 3 次均 10/10 通过。
- 同一断言在本次 P1 改动之前的全量运行中就失败过。
- 该用例只挂载 `TodayPage.vue`，该文件与 main 一致；main 全量 4 轮均 341/341 通过。
- 原因未定位，与本分支壳层改动是否有关未确认。从模板看，「未加载」与「不可用」两种状态共用同一个 `data-testid`，而用例只等元素出现，负载高时可能先命中未加载状态（未验证的推测）。

早先一轮（01:0x，高负载）的失败项在最后一轮未复现：ImportPreview 分页超时、h6-bm25 性能门槛、notifications 路由断言。

- 受 IA 变化影响的既有断言已更新并通过：`nav.test.ts`、`h4-router-offline.test.ts`（39 → 41 条路由）、`r3-ia-shell-eval.test.ts`、`AcademicRulesPage.test.ts`。
- 新增测试：项目 API 宽松解析与降级、项目 store 三态与跨项目迟到响应不回写。

## 5. 未验项

- 与 V2 的同视口截图对照：**未做**。
- 窄屏（≤1100px 面板改抽屉、≤860px 侧栏改抽屉）、键盘操作、减动效、关闭透明、高对比：**未在浏览器中实际验证**，仅有代码与样式块。
- 与 Delta 后端（`codex/0016-project`）联调：**未做**；接口按其代码与测试的契约编写。
- @ 选择器在真实候选数据下的表现：**未验**。
