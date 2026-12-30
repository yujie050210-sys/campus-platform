# 会话归属与旧入口

## 创建与读取

以下路径相对 `/api/v1`。`POST /conversations` 的 `project_id` 与 `context_mode="per_turn"` 必须同时提供，否则返回 422。`title` 可省略。

| 模式 | 创建与归属 | 读取 |
|---|---|---|
| `legacy` | 省略项目和模式，归入当前所有者的默认项目 | 旧列表 `GET /conversations` 仅返回未删除的 legacy 会话。旧详情可直接读取 |
| `per_turn` | 显式指定已有项目和模式 | 详情与消息读取须带 `?project_id={p}`，缺失或错配返回 404 |

**冻结口径差异。** 冻结要求 `per_turn` 会话 `scope="project"`。在 `e530bba`，`create_conversation` 只接受 `campus`、`personal`、`study`，缺省为 `campus`。提交 `scope="project"` 会被拒绝为 422。`project` 是会话来源候选的归属值。下一阶段需先确认 [O-012](../OPEN.md#遗留清单)，再统一两端契约。

按项目列举时 `GET /conversations?project_id={p}` 返回该项目下两种模式，按最后消息时间倒序。前端把旧会话放入历史分组。明确指定错误项目时，即使所有者相同，详情、改名、删除、消息读取和旧发送入口也返回 404。列表只展示查询项目的会话。

## 旧入口门禁

对于 `per_turn`，以下五个 `POST /conversations/{id}` 后缀均返回 409 `CONTEXT_MODE_UNSUPPORTED`。

- `/messages`
- `/messages/stream`
- `/prepare-retrieval`
- `/commit-local-answer`
- `/messages/cancel`

关联此类会话的 `POST /agent/runs` 与 `POST /agent/actions/{action_id}/confirm` 在创建、确认和幂等重放时也返回相同的 409。测试核对消息、Agent、学习计划和幂等记录没有新增。项目界面可创建会话、保留草稿，逐轮发送待 0017。

引用详情、反馈和 Agent 请求缺少显式项目边界，见 [O-001、O-002](../OPEN.md#遗留清单)。

## 升级和深链

`0016_project` 按所有者 ID 顺序创建默认项目，按 `conversation.user_id` 回填归属，保留旧 ID、标题、scope、创建与最后消息时间、删除标记和消息。旧会话继续使用 `legacy`，不会自动转为逐轮模式。

已登录且在线时，`/assistant/:id` 查归属后以 replace 跳到 `/p/:projectId/c/:id`，保留 query 和 hash。离线、查不到归属或读取失败时保留原地址。

依据为 [B02-02 会话与请求边界](../../superpowers/plans/2026-11-15-B02会话请求边界冻结验收.md)、[PR #4](https://github.com/yujie050210-sys/campus-platform/pull/4) 和 [PR #6](https://github.com/yujie050210-sys/campus-platform/pull/6)。对照[服务](../../../backend/app/conversations/service.py)、[Agent 门禁](../../../backend/app/agent/runtime.py)、[项目回归](../../../backend/tests/test_projects.py)与[前端路由](../../../frontend/src/router/index.ts)。
