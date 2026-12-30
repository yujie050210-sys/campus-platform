# 会话归属与旧入口

## 创建与读取

以下路径相对 `/api/v1`。`POST /conversations` 的 `project_id` 与 `context_mode="per_turn"` 必须同时提供，否则返回 422。`title` 可省略。

| 模式 | 创建与归属 | 读取 |
|---|---|---|
| `legacy` | 省略项目和模式，归入当前所有者的默认项目 | 旧列表 `GET /conversations` 仅返回未删除的 legacy 会话。旧详情可直接读取 |
| `per_turn` | 显式指定已有项目、模式和 `scope="project"` | 详情与消息读取须带 `?project_id={p}`，缺失或错配返回 404 |

0017 按 O-012 A 方案校验新建请求。存量逐轮会话保留数据库原值，列表、详情、改名、创建重放和导出统一返回 `project`。旧三值及省略范围仅兼容已匹配的 0016 逐轮创建回执。列表按模式过滤，旧三值只匹配 legacy。

按项目列举时 `GET /conversations?project_id={p}` 返回该项目下两种模式，按最后消息时间倒序。前端把旧会话放入历史分组。明确指定错误项目时，即使所有者相同，详情、改名、删除、消息读取和旧发送入口也返回 404。列表只展示查询项目的会话。

## 旧入口门禁

对于 `per_turn`，以下五个 `POST /conversations/{id}` 后缀均返回 409 `CONTEXT_MODE_UNSUPPORTED`。

- `/messages`
- `/messages/stream`
- `/prepare-retrieval`
- `/commit-local-answer`
- `/messages/cancel`

关联此类会话的 `POST /agent/runs` 与 `POST /agent/actions/{action_id}/confirm` 在创建、确认和幂等重放时也返回相同的 409。测试核对消息、Agent、学习计划和幂等记录没有新增。逐轮发送使用独立入口 `POST /conversations/{id}/turns?project_id={p}`。发送和重放要求显式来源，读取按当前授权核对冻结依赖。上线须通过联合验收、独立复评及所有者签收。

引用详情和反馈要求逐轮会话显式传入项目，旧会话可以省略。Agent 传入项目时反查会话归属，旧键继续沿用原指纹。

## 升级和深链

`0016_project` 按所有者 ID 顺序创建默认项目，按 `conversation.user_id` 回填归属，保留旧 ID、标题、scope、创建与最后消息时间、删除标记和消息。旧会话继续使用 `legacy`，不会自动转为逐轮模式。

已登录且在线时，`/assistant/:id` 查归属后以 replace 跳到 `/p/:projectId/c/:id`，保留 query 和 hash。离线、查不到归属或读取失败时保留原地址。

依据为 [B02-02 会话与请求边界](../../superpowers/plans/2026-11-15-B02会话请求边界冻结验收.md)、[PR #4](https://github.com/yujie050210-sys/campus-platform/pull/4) 和 [PR #6](https://github.com/yujie050210-sys/campus-platform/pull/6)。对照[服务](../../../backend/app/conversations/service.py)、[Agent 门禁](../../../backend/app/agent/runtime.py)、[项目回归](../../../backend/tests/test_projects.py)与[前端路由](../../../frontend/src/router/index.ts)。
