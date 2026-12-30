# 项目与来源契约

项目七接口沿用 [PR #4](https://github.com/yujie050210-sys/campus-platform/pull/4) 的 `0016_project`。0017 增加按轮复核和撤权清理。下列路径相对 `/api/v1`，`{p}` 为当前所有者的项目 ID。服务从认证上下文取所有者，写操作按现有 CSRF 规则执行。项目创建、修改和替换来源支持 `X-Idempotency-Key`。

## 七个入口

| 方法与路径 | 请求 | 成功响应 |
|---|---|---|
| `GET /projects` | 无 | `{items: Project[]}`，默认项目优先 |
| `POST /projects` | `{name,description?}` | `Project`，新项目零挂载 |
| `GET /projects/{p}` | 无 | `Project` |
| `PATCH /projects/{p}` | `{expected_revision,name?,description?}`，至少一个变更字段 | `Project` |
| `GET /projects/{p}/sources` | 无 | `{project_id,revision,items: SourceIntent[]}` |
| `PUT /projects/{p}/sources` | `{expected_revision,sources: SourceIntent[]}` | `{project_id,revision,items: SourceIntent[]}` |
| `GET /projects/{p}/context-options` | `q?`、`kinds?`、`cursor?`、`limit?` | `{items:[{kind,source_id,version,title,scope,preview}],next_cursor}` |

`Project={id,name,description,is_default,revision,created_at,updated_at}`。名称去首尾空格后 1–160 字符，描述最多 1,000 字符。`expected_revision` 为正整数。项目编辑与来源替换共用同一版本号。

## 保存意向与重新授权

`SourceIntent={kind,source_id,version,mode?}`。`kind` 取 `file`、`pack`、`session`，ID 和版本都是字符串。`mode` 缺省为 `default`，也可传 `fixed`。文件 default 只匹配最新可读版本，fixed 可明确选择仍可读的历史版本。知识包与会话均要求当前版本一致。

- `file` 使用文档 ID 与版本 ID。仅限所有者可读的个人文件和当前学校可读的校园资料。
- `pack` 使用导入批次标识和成员版本 ID 集合的摘要。任一成员失去可读性，整包退出候选。
- `session` 使用同项目未删除的会话 ID 和最近消息时间。候选的 `scope` 为 `project`，与会话创建参数的区别见[会话契约](conversations.md#创建与读取)。

`project_source` 只保存选择意向。读取时逐项复核权限和版本，隐藏失效项。替换时在写事务内逐项复核，幂等重放也先复核。任一项失效则整体拒绝，原列表保持不变。`sources: []` 清空项目来源。最多 100 项，同一 `(kind,source_id)` 只能出现一次。

项目不存在、归属不符或提交的来源已不可用返回 404。项目版本不匹配返回 409 `REVISION_CONFLICT`。可读来源的选择版本已变化返回 409 `SOURCE_UNAVAILABLE`，先刷新再提交。重复来源、非法参数或游标返回 422。并发写入可能返回 409 `MUTATION_IN_PROGRESS`。

## 候选与分页

先授权，再按标题检索和分页。`kinds` 可重复或用逗号分隔，默认全部。`limit` 默认 25，范围 1–100。按 `(kind,source_id)` 字典序返回，每份文件取最新可用版本。`next_cursor=null` 表示末页。游标绑定所有者、工作区及代次、项目、类型和搜索词，重启后应从第一页开始。

显示层使用 `SCOPE_LABELS` 将 `personal`、`campus`、`project` 映射为「个人资料」「校园资料」「当前项目」。未知英文键显示「其他」。

核对入口为 [请求模型](../../../backend/app/projects/schemas.py)、[写入与重验](../../../backend/app/projects/service.py)、[候选过滤](../../../backend/app/projects/candidates.py) 和 [项目测试](../../../backend/tests/test_projects.py)。
