# Folio 决策记录

只追加。新结论引用被替代的编号，保留原记录。日期为合并或交接登记日。每行的文件路径相对仓库根目录。

| 编号 | 日期 | 结论 | 理由 | 状态 | 影响文件 |
|---|---|---|---|---|---|
| D-001 | 2026-12-24 | 冻结 `SourceIntent={kind,source_id,version,mode?}`，`kind=file/pack/session`。`PUT /projects/{p}/sources` 接收 `{expected_revision,sources}`，`GET` 返回 `{project_id,revision,items}`。`context-options` 返回 `{items:[{kind,source_id,version,title,scope,preview}],next_cursor}` | 写入意向和候选展示各有稳定字段 | 已冻结 | `backend/app/projects/{schemas,routes,service,candidates}.py` |
| D-002 | 2026-12-24 | `per_turn` 禁用五个旧发送入口及关联会话的 Agent 创建、确认和重放，返回 409。同所有者跨项目访问返回 404 | 在逐轮授权完善前封住旧入口 | 已执行 | `backend/app/conversations/{routes,service,snapshots}.py`、`backend/app/agent/runtime.py` |
| D-003 | 2026-12-24 | 旧会话按所有者确定性归入默认项目，保留 ID、标题、scope、时间和深链。旧列表默认只读 `legacy` | 升级后仍能定位原会话和消息 | 已冻结 | `backend/migrations/versions/0016_project.py`、`backend/tests/test_project_migration.py` |
| D-004 | 2026-12-26 | D1 单校绑定，新项目零挂载 | 避免继承无关资料 | 已执行 | `backend/app/projects/service.py`、`backend/app/core/schema_contract.py` |
| D-005 | 2026-12-26 | D2 历史会话保留历史分组，不自动转为逐轮会话。`/assistant/:id` 按归属跳转 `/p/:projectId/c/:id` | 旧链接继续可用 | 已执行 | `frontend/src/stores/projects.ts`、`frontend/src/router/index.ts` |
| D-006 | 2026-12-26 | D3 知识库默认不挂载，按轮显式选择 | 用户需要知道每轮用了哪些材料 | 选择器已交付，逐轮授权待 0017 | `frontend/src/components/ContextPicker.vue`、`backend/app/projects/candidates.py` |
| D-007 | 2026-12-26 | D4 内置工具只读，学习写操作经确认 | 让用户在落库前核对变更 | 已定方向 | `backend/app/agent/runtime.py` |
| D-008 | 2026-12-26 | D5 长期记忆默认关闭 | 限制跨轮数据留存 | 已定方向 | `backend/app/conversations/service.py` |
| D-009 | 2026-12-26 | D6 云端数据先用合成数据和已授权校园资料 | 将数据授权与本机验收分开 | 已定边界 | `deploy/CLOUD-HANDOFF.md`、`ASSET_LICENSES.md` |
| D-010 | 2026-12-26 | D7 `/schedule` 并入 `/plans` 周视图 | 统一任务规划入口 | 已定方向，现有独立路由保留 | `frontend/src/router/index.ts`、`frontend/src/views/SchedulePage.vue` |
| D-011 | 2026-12-26 | D8 Folio 使用衬线字标 | 对齐轻玻璃壳层的视觉基准 | 已执行 | `frontend/src/styles/folio.css`、`frontend/src/components/AppShell.vue` |
| D-012 | 2026-12-26 | 英文 scope 必须经 `SCOPE_LABELS` 映射为中文，无豁免。未知键显示「其他」 | 避免候选归属泄露内部键 | P1 已修复，项目名见 O-008 | `frontend/src/api/projects.ts`、`frontend/src/components/ContextPicker.vue` |
| D-013 | 2026-12-23 | UTC 跨日断言用独立 PR #5 修复，仅改测试和 mock | 统一上海业务日，保留原断言 | 已合并 | `frontend/src/offline/__tests__/mockSyncServer.ts`、`frontend/src/views/TodayPage.test.ts` |
| D-014 | 2026-12-24 | 所有者授权将仓库改为 public，随后重跑 Actions | 私有仓库计费拦截导致任务未启动 | 已执行，重跑已启动 | `.github/workflows/ci.yml`、GitHub 仓库设置 |
| D-015 | 2026-12-30 | 采用 Bravo 定稿的 `docs/folio/` 逐阶段交接流程 | 让下一阶段能按 SHA 复核证据和遗留 | 已签收（PR #7） | `docs/folio/STATE.md`、`docs/folio/STAGES/_TEMPLATE.md` |
| D-016 | 2026-12-30 | 冻结要求为 `per_turn` 会话 `scope="project"`。现行 API 以 `project_id` 和 `context_mode` 表示归属，`scope="project"` 仅用于候选 | 防止按目标形状调用现行 API 时触发 422 | 差异待确认，见 O-012 | `backend/app/conversations/service.py`、`backend/tests/test_projects.py`、`frontend/src/api/projects.ts` |

[PR #5](https://github.com/yujie050210-sys/campus-platform/pull/5) · [PR #4](https://github.com/yujie050210-sys/campus-platform/pull/4) · [PR #6](https://github.com/yujie050210-sys/campus-platform/pull/6) · [计费拦截记录](https://github.com/yujie050210-sys/campus-platform/actions/runs/51436694626/attempts/1)
