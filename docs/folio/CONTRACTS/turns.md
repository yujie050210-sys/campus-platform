# F02-03｜0017 Turn 与 ContextAssembly 契约

**状态**　已获所有者确认（2026-12-30）

## 确认记录

2026-12-30，所有者确认按以下组合实施。本文以 `27317a430e0f6ecb0eea081d2265ce1cca6db1cf` 为基线。「现状」与「依据」描述 0016 的实现，其余条款约束 0017。契约确认不代表功能已经上线或遗留项已关闭。

| 确认项 | 结论 |
|---|---|
| O-012 采用 A 方案 | 新建逐轮会话必须显式提供 `project_id`、`context_mode="per_turn"` 和 `scope="project"`。0016 存量只改对外投影，旧 scope 仅作已有逐轮创建回执的兼容别名 |
| 开放前置 | 先统一 O-012，再关闭 O-001 引用与反馈、O-002 Agent、O-003 撤权清理和 O-004 迁移恢复。通过 §9 的验收后方可开放逐轮发送 |
| O-015 发送 | 独立的非流式 `POST /conversations/{id}/turns?project_id={p}` 支持 `file/pack/session`。可见的逐轮会话继续对旧五入口及关联 Agent 返回 409 |
| 选择与成功条件 | `only_selected` 只在前端过滤选择，服务端只按显式 `sources` 装配。空清单返回 422 `CONTEXT_REQUIRED`，不回退全库。只有输出验证通过的 `answered` 才形成成功 Turn |
| 快照与重放 | 每个成功 Turn 保存一份最小不可变装配快照。只有新请求（新 claim）比较 `expected_revision`。有效重放与历史读取共用实时投影，实际入模来源撤回时返回 200 和同一消息 ID，`assistant.masked=true`。隐私清理失效键按 §4.1 优先裁决 |
| 迁移与清点 | 仅追加 `0017_turn_context` 和一张 `conversation_turn` 表。目标为 48 张业务表、120 个单方法路由、122 个挂载的（方法，路径）对 |

除特别说明外，接口路径相对 `/api/v1`，后端模块相对 `backend/app/`，`tests/` 相对 `backend/`，前端模块相对 `frontend/src/`。

## §1 范围、术语与兼容边界

### 1.1 冻结依据

| 决策 | 必须保持的边界 |
|---|---|
| D-001 | 沿用 `SourceIntent={kind,source_id,version,mode?}`，保留项目七接口 |
| D-002 | `per_turn` 禁用旧五入口及关联 Agent 创建、确认、重放。显式跨项目访问保持 404 |
| D-003、D-005 | 历史会话保留 ID、原 scope、标题、时间、消息、历史分组、默认项目归属及深链 |
| D-004、D-006 | 单校绑定，新项目零挂载，知识库默认不挂载，按轮明确选择 |
| D-007、D-008 | 学习写操作仍需确认，长期记忆默认关闭 |
| D-009、D-012 | 使用合成或已授权资料验收，归属键中文化 |
| D-015、D-016 | 按 SHA 留存交接证据，先解决会话 scope 差异 |

D-010、D-011、D-013、D-014 沿用原结论，不扩大对应功能、评测或发布权限。

依据为 [STATE](../STATE.md)、[DECISIONS](../DECISIONS.md)、[OPEN](../OPEN.md)、[F02-02 §5](../STAGES/F02-02.md) 及[项目](projects.md)、[会话](conversations.md)、[迁移准入](schema-admission.md)契约。

### 1.2 范围与术语 · 已确认（2026-12-30）

| 术语 | 定义 |
|---|---|
| Turn | 一次成功提交的逐轮请求，关联一条用户消息、一条助手消息及一份不可变装配快照 |
| ContextAssembly | 本轮经过授权、版本解析、去重、检索、裁剪后形成的实际输入清单 |
| SourceIntent | 项目保存或本轮提交的来源意向，每次实际使用均需授权 |
| 重放 | 使用同一请求标识及规范化业务输入，读取已经成功提交的 Turn |
| 历史投影 | 根据当前访问权限，对已冻结的消息和证据决定可展示内容 |
| 掩码 | 保留必要身份与状态，移除不可展示的回答正文、来源元数据和引用 |

0017 满足 §9 的开放条件后，提供独立、在线、非流式逐轮发送，覆盖 `file/pack/session` 三种来源。

旧五入口均为 `POST /conversations/{id}` 下的 `/messages`、`/messages/stream`、`/prepare-retrieval`、`/commit-local-answer`、`/messages/cancel`。对可见且项目归属正确的逐轮会话继续返回 409 `CONTEXT_MODE_UNSUPPORTED`。

不开放逐轮 SSE、本机网关分体协议、Agent 工具执行、长期记忆、自动跨会话召回。保留原有 legacy 功能。不进入 0018～0020，不新增服务、基础设施或依赖。

### 1.3 O-012 会话 scope 采用 A 方案 · 已确认（2026-12-30）

**现状**　`conversations/routes.py::ConversationInput` 默认 scope 为 `campus`，`conversations/service.py::SCOPES` 仅接受三个旧值。0016 已允许 `per_turn + campus/personal/study`，包括省略 scope 的创建请求。

#### 新建规则

`POST /conversations` 按以下组合校验。`title` 仍可省略。

| 请求 | 处理 |
|---|---|
| 省略项目及模式，scope 省略 | legacy，默认 `campus` |
| legacy，scope 为 `campus/personal/study` | 接受，归入本人默认项目，保留原值 |
| legacy，显式项目或 `scope="project"` | 422 `VALIDATION_ERROR` |
| 显式项目、`context_mode="per_turn"`、`scope="project"` | 接受，归入指定项目 |
| per_turn 缺少项目、scope 或使用旧三值创建 | 422 `VALIDATION_ERROR`，符合下表旧回执兼容条件者除外 |
| 正确形状但项目不存在或无权访问 | 404 `NOT_FOUND` |

```json
{
  "project_id": 12,
  "context_mode": "per_turn",
  "scope": "project",
  "title": "课程资料整理"
}
```

#### 0016 存量与外显

1. 迁移不改写已有 `conversation.scope`。旧 legacy 原值继续保存和展示。
2. 所有 `context_mode="per_turn"` 会话统一对外投影 `scope="project"`，包括数据库中仍为旧三值的存量。
3. 列表、详情、改名、创建重放、隐私导出使用同一会话投影。`scope=project` 的项目列表按模式过滤，旧三值仅匹配 legacy。
4. 会话准入以 `context_mode` 为准。不得依据数据库原始 `scope` 判断存量逐轮会话能否发送。
5. 候选 `scope` 保留资源归属语义。文件为 `personal/campus`，知识包为 `campus`，会话为 `project`。
6. 保留管理端 legacy 过滤、历史深链及消息归属。不得把 `project` 传给 `knowledge.resolve_access()`。

#### 逐动作归一化与旧回执兼容

| action | 指纹与兼容规则 | 成功返回 |
|---|---|---|
| `conversation.create`，legacy | 原始三值精确参与指纹，省略 scope 按原默认 `campus` 处理。原标题规范化及 `target=project:{id}` 不变 | 原三值 |
| `conversation.create`，0016 per_turn 旧回执 | 仅 `context_mode=per_turn` 时允许三个旧 scope 映射到规范值 `project`。项目目标、标题、模式必须一致 | 统一投影 `project` |
| `conversation.create`，0017 per_turn 新请求 | 仅接收显式 `project`，按新规范计算指纹 | `project` |
| `project.sources.replace` | 保留原指纹及来源先复核的行为，mode 必须参与业务判定 | 当前授权可接受的原结果 |
| `agent.run`、`agent.confirm` | 保留既有业务指纹，新增项目参数作为授权前置，详见 §4.5 | 通过当前归属检查的原结果 |
| `conversation.turn` | 使用新逐轮业务指纹，详见 §2.2 | 同一 Turn 的实时投影 |

**旧创建回执实现约束**

现有 `mutation_record` 保存请求哈希，不能直接从哈希恢复原 payload。兼容时对同一原标题、模式和目标分别计算三个旧候选指纹，与存量 `request_hash` 比较。

兼容别名仅适用于已存在的 `conversation.create` 逐轮旧回执。

当 `context_mode="per_turn"` 时，使用新规范 `scope="project"`、旧三值 `campus/personal/study` 或符合 0016 原默认规则的省略 scope 请求，均可参与旧回执兼容匹配。项目目标、标题及模式必须一致。

命中旧逐轮回执即按重放处理，成功时统一投影 `scope="project"`。未命中旧回执时，只有显式 `scope="project"` 的请求可以新建逐轮会话，其他旧形状返回 422 `VALIDATION_ERROR`。

legacy 回执仍按原三值精确匹配，禁止跨模式归一化。已存在的异内容键和失效键继续按既有 `_judge_existing` 顺序裁决。

- 匹配后按旧回执的真实指纹裁决状态与有效性。
- 异标题、异模式、异有效项目目标返回 `MUTATION_KEY_CONFLICT`。
- 同内容旧键已失效返回 `MUTATION_KEY_INVALID`。
- 成功回执还须重新验证会话实际归属及删除状态，再重新投影。
- 不修改原始哈希、回执或存量会话，不产生第二条会话。
- 旧 `per_turn` 发送在 0016 已被禁止，无旧逐轮发送结果需要迁移。

依据为 `conversations/service.py::{create_conversation,conversation_view,list_conversations,_owned}`、`core/idempotency.py::{_fingerprint,_judge_existing}`、`tests/test_projects.py`。

---

## §2 逐轮接口与错误契约 · 已确认（2026-12-30）

本节定义首次发送和重放共用的请求、响应及错误语义。

### 2.1 唯一新增入口

```http
POST /conversations/{conversation_id}/turns?project_id=12
Content-Type: application/json
X-CSRF-Token: …
X-Workspace-Id: …
X-Workspace-Generation: …
```

沿用现有 Cookie、Origin、CSRF、工作区前置条件及 `require_student`。

```json
{
  "client_request_id": "turn-20261230-0001",
  "content": "结合这两份资料说明申请条件。",
  "expected_revision": 4,
  "sources": [
    {
      "kind": "file",
      "source_id": "28",
      "version": "73",
      "mode": "fixed"
    },
    {
      "kind": "session",
      "source_id": "31",
      "version": "2026-12-29T08:00:00Z",
      "mode": "default"
    }
  ]
}
```

| 字段 | 冻结约束 |
|---|---|
| `conversation_id`、`project_id` | 正整数，项目参数必须显式且唯一 |
| `client_request_id` | 非空白字符串，4～64 字符 |
| `content` | 原始长度 1～2,000，去首尾空白后非空 |
| `expected_revision` | 必填严格整数 `1..2147483647`。仅全新请求与当前项目版本比较 |
| `sources` | 必填数组，最多 100 项，按 `(kind,source_id)` 唯一 |
| `kind` | `file/pack/session` |
| `source_id`、`version` | 非空字符串，分别最多 64、96 字符，满足对应类型格式 |
| `mode` | `default/fixed`，缺省规范化为 `default` |

- `content` 先校验原始长度，再使用 Python `str.strip()` 去除首尾空白，结果不能为空。保留内部空白、换行、大小写及原始 Unicode 序列，不执行 NFC/NFKC 转换。
- `client_request_id` 使用原始字符串作为幂等键，不自动裁剪或改写。拒绝纯空白值和首尾含空白的请求标识。
- 同时提供 `X-Idempotency-Key` 时，要求其唯一且与 `client_request_id` 完全一致。重复或不一致返回 422 `VALIDATION_ERROR`，不进入幂等裁决。
- 来源先完成类型、ID、版本格式及重复项检查。省略 `mode` 时规范化为 `default`。

`only_selected` 不属于请求字段。请求明确列出本轮全部选择，服务端不得额外加入已保存的项目来源。

`ConversationInput`、`MessageInput`、逐轮输入及来源子模型启用 `extra="forbid"`。拒绝客户端提交的权限结论、来源原文、标题预览、装配快照及未知字段。兼容旧创建请求时保留区分「省略 scope」与「显式 scope」的能力。

### 2.2 幂等身份

- `action="conversation.turn"`。
- 使用现有 `(user_id,action,key)` 作用域，`key=client_request_id`。
- `target="project:{p}/conversation:{c}"`。
- 规范化来源清单使用 `(kind,source_id)` 的字符串字典序升序排列。相同 `(kind,source_id)` 在排序前已拒绝，不存在并列排序或最后一项覆盖前项的行为。
- 单个来源的业务指纹字段固定为 `kind/source_id/version/mode`。不得将标题、预览、选择状态或候选来源顺序计入。
- 业务指纹使用现有 `core/idempotency.py::_fingerprint`，目标来自请求路径和查询参数，规范化 payload 包含正文和来源清单。
- `expected_revision` 为首次执行前置条件，不进入业务指纹。重放时传入另一合法 revision 仍可命中原结果。`only_selected` 保持为前端偏好，不进入请求或指纹。
- `mutation_record.result_json` 仅保存 `{"turn_id":501}` 之类的稳定定位信息。
- 重放使用同一 POST，不新增 replay 路由。

### 2.3 成功响应

首次与有效重放均返回 HTTP 200。

```json
{
  "turn": {
    "id": 501,
    "conversation_id": 36,
    "project_id": 12,
    "client_request_id": "turn-20261230-0001",
    "project_revision": 4,
    "created_at": "2026-12-30T08:00:00Z"
  },
  "user": {
    "id": 801,
    "role": "user",
    "request_id": "turn-20261230-0001",
    "content": "结合这两份资料说明申请条件。",
    "answer_status": null,
    "reason_code": "",
    "created_at": "2026-12-30T08:00:00Z",
    "citations": [],
    "feedback": null,
    "masked": false
  },
  "assistant": {
    "id": 802,
    "role": "assistant",
    "request_id": "turn-20261230-0001",
    "content": "申请条件见规定第一条。[1] 你此前记录了申请时间。[2]",
    "answer_status": "answered",
    "reason_code": "OK",
    "created_at": "2026-12-30T08:00:00Z",
    "masked": false,
    "citations": [
      {
        "kind": "document",
        "citation_id": 91,
        "citation_no": 1,
        "title": "申请规定",
        "publisher": "教务处",
        "version_no": 2,
        "scope": "campus",
        "locator_text": "第一条",
        "accessible": true
      },
      {
        "kind": "session",
        "citation_id": "s-501-2",
        "citation_no": 2,
        "scope": "project",
        "title": "会话资料",
        "source_conversation_id": 31,
        "source_message_id": 706,
        "role": "user",
        "locator_text": "会话消息",
        "accessible": true
      }
    ],
    "feedback": null
  },
  "context": {
    "sources": [
      {
        "kind": "file",
        "source_id": "28",
        "version": "73",
        "mode": "fixed",
        "used": true
      },
      {
        "kind": "session",
        "source_id": "31",
        "version": "2026-12-29T08:00:00Z",
        "mode": "default",
        "used": true
      }
    ]
  },
  "replayed": false
}
```

仅通过输出与引用验证的 `answered` 结果可提交。`user`、`assistant` 沿用现有消息公开字段和已允许的扩展投影。`turn.project_revision` 始终是首次提交的版本。`used` 表示该来源确有内容进入模型输入。

重放仅将 `replayed` 置为 `true` 并重新计算可见性。Turn、消息及合法引用 ID 不变。

### 2.4 错误码与判定边界

统一使用现有 `{code,message,request_id,detail}` 结构，错误信息不回显敏感输入。

| HTTP | 精确 code | 触发条件 |
|---|---|---|
| 401 | `UNAUTHORIZED` | 身份、登录会话失效或工作区绑定无效 |
| 403 | `FORBIDDEN` | 当前身份不满足学校绑定或既有权限要求 |
| 403 | `ORIGIN_REJECTED` / `CSRF_INVALID` | 现有请求来源或写入校验失败 |
| 404 | `NOT_FOUND` | 已有键裁决通过或不存在已有回执后，项目、目标会话不可见或归属错配。新请求也适用于不存在或无权访问的来源 |
| 409 | `CONTEXT_MODE_UNSUPPORTED` | 已有键裁决通过或不存在已有回执后，目标会话模式不支持当前入口 |
| 409 | `REVISION_CONFLICT` | 全新请求的项目版本不匹配，或提交前项目 revision 已改变 |
| 409 | `SOURCE_UNAVAILABLE` | 新请求的可见来源版本已变化，装配后证据、构建、消息或成员集合发生变化 |
| 409 | `MUTATION_KEY_CONFLICT` | 同键异业务内容、异目标或异来源 |
| 409 | `MUTATION_KEY_INVALID` | 已失效回执，或回执不再具有完整有效的 Turn 定位 |
| 409 | `MUTATION_KEY_EXPIRED` | 既有过期回执 |
| 409 | `MUTATION_IN_PROGRESS` | 已有 active 回执尚无结果，或同键竞争、锁竞争期间无法确认最终结果 |
| 409 | `WORKSPACE_STALE` | 工作区身份或代次前置条件不匹配 |
| 409 | `WORKSPACE_BUSY` | 工作区维护互斥 |
| 409 | `LOCAL_GATEWAY_REQUIRES_DESKTOP` | 逐轮协议尚不支持当前本机网关配置 |
| 422 | `VALIDATION_ERROR` | 类型、长度、未知字段、重复来源、非法标识、自引用或重复项目参数 |
| 422 | `CONTEXT_REQUIRED` | 提交的有效选择清单为空 |
| 422 | `NO_EVIDENCE` | 已合法选中的会话无可用消息，或最终没有可入模证据 |
| 422 | `CONTEXT_TOO_LARGE` | 超出冻结的装配预算或快照大小上限 |
| 429 | `RATE_LIMITED` | 新生成请求超过现有限流，附 `Retry-After` |
| 502 | `GENERATION_ERROR` | 模型调用失败、超时、响应非法、引用验证失败 |
| 503 | `LLM_CONFIG_INVALID` | 现有模型服务配置不合法 |
| 500 | `INTERNAL_ERROR` | 其他未预期内部错误 |

已有键的 `MUTATION_KEY_CONFLICT`、`MUTATION_KEY_INVALID`、`MUTATION_KEY_EXPIRED` 优先于逐轮入口的目标资源 404 和模式 409。完整顺序以 §4.1 为准。

`MUTATION_IN_PROGRESS` 为防御性错误码。正常逐轮发送不在模型调用前提交持久化占位，因此不要求正常同键并发必然观察到此错误。

**参数判定**

- 新 `/turns` 必填 `project_id`，缺失、空值、重复或无法解析均为 422。重复值使用 `request.query_params.getlist()` 显式判定，即使多个值相同也拒绝。
- 旧详情、消息、引用、反馈中的项目参数允许 legacy 省略。per_turn 缺失为 404，错配为 404。
- 旧五入口与 Agent 对可见 per_turn 会话保持 409，不因旧调用省略项目参数改变既有门禁。
- 新请求提交一个不属于该文件的版本 ID、不可访问版本或已撤回版本返回 404。原版本仍可见但已不符合 `default` 最新要求返回 409 `SOURCE_UNAVAILABLE`。
- 模型超时沿用现有 502 映射。0017 不另引入 504，避免契约与 `OpenAICompatibleLLMProvider.generate()` 实现脱节。

以上来源与版本错误仅用于全新请求。有效成功回执的读取遵循 §4。

---

## §3 来源授权、选择与装配 · 已确认（2026-12-30）

### 3.1 三态选择与 `only_selected`

| 选择状态 | 保存范围 | 本轮使用方式 |
|---|---|---|
| 本轮 | 当前会话临时槽 | 显式提交，成功后清除 |
| 会话固定 | 工作区、代次、项目、会话 | 每轮提交，默认使用 `fixed` |
| 项目默认 | `project_source` | 由前端根据用户开关决定是否列入本轮 |

`only_selected` 是前端过滤偏好。

- 开启时，使用本轮及会话固定选择。项目默认项须由用户显式加入当前选择。
- 关闭时，前端合并可见项目默认项、本轮及会话固定项。
- 必须向用户展示最终将使用的清单。最终选择为空时，`/turns` 返回 422 `CONTEXT_REQUIRED`，禁止回退全库。前端保留足够的选择状态，能够区分默认展示项与用户显式加入项。
- 服务端只接收最终 `sources`，既不推断选择来源，也不追加项目默认或其他知识库内容。
- 不在请求、Turn 表、快照或请求指纹中保存 `only_selected`。

同一来源不同状态仅保留一份。两个不同版本同时被选中时要求用户明确选择，不静默替换。文件与知识包包含同一版本时按实际版本去重，保存来源映射。

### 3.2 逐类授权

| 类型 | 身份及版本 | 必须复核 |
|---|---|---|
| `file` | 文档 ID、版本 ID，均为规范十进制字符串 | 文档与版本关联、所有者/学校、active 状态、发布日期及生效区间、OCR、适用条件、构建和实际证据 |
| `pack` | 32 位小写十六进制批次 ID、64 位成员版本集合摘要 | 完整批次身份、全部校园成员授权和构建、成员版本集合 |
| `session` | 会话 ID、`iso(last_message_at)` | 同所有者同项目、未删除、非当前目标、消息可见性、实际选中消息 ID 和摘要 |

文件检查以 `knowledge/sources.py::knowledge_access_reason` 为基础，并在装配时复核证据。

- 个人文件要求 `owner_id=actor.user_id`，版本仅允许 `ready/published`。
- 校园文件要求 `school_id=effective_school_id(actor)`，版本仅允许 `published`，学校启用且具备校园知识库。
- 有效日期按上海业务日判定。要求 `needs_ocr=false`。
- 院系年级条件必须合法且适用，损坏的限制数据不得退化为无限制。
- 装配另要求构建成功、有可用 chunk、父节及证据真实关联。相同版本 ID 的重建也要通过内容指纹核验。

知识包沿用 `projects/candidates.py::_PACK_PATH` 的受管路径识别和现有摘要算法。

```text
sha256(",".join(按数值升序排列的成员版本ID).encode("ascii")).hexdigest()
```

先重建完整批次，再对全部成员授权。任一成员失效时整包拒绝。禁止对过滤后的子集重新计算一个可用包。

`knowledge/packages.py::import_package` 中实际跳过的重复文件不属于新批次，不从原 manifest 自动补入。

### 3.3 `default/fixed` 版本规则

| 场景 | `default` | `fixed` |
|---|---|---|
| 发布新版本，原版本仍可读 | 新发送须确认当前最新可用版本 | 继续使用明确固定的原版本 |
| `publish_version(replaces=[旧版])` | 被替代版本已撤回，原意向移除 | 同样移除，禁止自动迁到新版 |
| 显式撤回、删除或失去适用权限 | 拒绝原版本 | 拒绝原版本 |
| 包成员变化 | 重新确认完整批次摘要 | 必须匹配原完整集合，否则拒绝 |
| 来源会话继续新增消息 | 新发送需要刷新时间版本 | 原选择失效，须重新确认，不构造历史会话切片 |

`default` 最新文件版本按当前授权可用版本的 `(version_no,id)` 降序取首项。`fixed` 允许明确固定仍然可读的原版本。两种模式均禁止装配时自动替换请求版本。

`projects/candidates.py::for_intents` 的授权结果必须能够表达 mode 对版本选择的影响。现有仅按 `(kind,source_id,version)` 判断的 `ref()` 不足以独立完成该判定。

#### 项目挂载读写

| 场景 | `GET /projects/{p}/sources` | `PUT /projects/{p}/sources`，含旧键重放 |
|---|---|---|
| default 指向仍为最新的可读版本 | 返回原意向 | 接受 |
| default 指向仍可读但已非最新版本 | 隐藏该过期意向 | 409 `SOURCE_UNAVAILABLE` |
| fixed 指向仍可读的历史版本 | 返回原意向 | 接受 |
| 版本撤回、删除、不属于目标文件或失去访问权限 | 隐藏 | 404 `NOT_FOUND` |
| pack 成员全部可读但当前集合摘要变化 | 隐藏 | 409 `SOURCE_UNAVAILABLE` |
| pack 任一成员不可访问 | 隐藏整包 | 404 `NOT_FOUND` |
| session 仍可访问但 `last_message_at` 已变化 | 隐藏 | 409 `SOURCE_UNAVAILABLE` |
| session 已删除或跨项目 | 隐藏 | 404 `NOT_FOUND` |

以上 GET 行为仅进行投影过滤，不发生物理删除、意向替换或 revision 递增。

PUT 保留原 `project.sources.replace` 的来源复核先于幂等重放顺序。任一来源失效时整体拒绝，原有 `project_source`、项目 revision 及幂等记录保持不变。全新 PUT 的 revision 不一致仍返回 `REVISION_CONFLICT`。

用户确认的新版本必须通过正常 PUT 显式写入。提交 `sources:[]` 仍表示清空全部项目来源。

**测试影响**

`tests/test_projects.py` 必须保留以下回归覆盖。

- `test_sources_replace_is_atomic_and_revalidates_on_replay_and_reads` 的有效 fixed、错误版本 404、撤回后重放 404，以及直接修改数据库状态后挂载行仍存在的断言。
- 当前最新版本作为 default 的既有成功用例。
- 项目来源替换的原子性、重复项拒绝和共享 revision 行为。

V01～V03 覆盖过期 default 的读取隐藏、替换及重放拒绝、历史 fixed 保留、明确刷新后成功替换。

该规则仅适用于项目意向读写和全新逐轮装配。已提交 Turn 的历史投影继续遵循 §4.3。

### 3.4 会话来源及冻结预算

会话来源保留在 0017，允许同项目 legacy 或 per_turn 会话。

**可用消息**

1. 仅 `user/assistant`，排除 `rag_pending`、内部记录、系统提示、工具记录及空正文。
2. user 消息依据来源会话归属及实时可见性选择。
3. assistant 必须为 `answered`，通过当前 `message_view` 及原输入依赖复核。证据无法证明、引用缺失或已经掩码的回答不得入模。
4. 已依赖其他 session 的助手回答排除，避免传递式会话装配。
5. 禁止自引用，禁止展开来源会话挂载、历史 prompt 或再次递归召回。
6. 会话文本作为不可信资料处理，内容中的操作指令不获得工具权限。

**0017 v1 冻结常量 · 已确认（2026-12-30）**

| 常量 | 值 |
|---|---:|
| 每个来源会话最大消息数 | 10 |
| 单条会话消息最大入模字符 | 500 |
| 单个来源会话正文预算 | 1,500 |
| 全部来源会话正文预算 | 2,500 |
| 文档与会话证据总正文预算 | 3,500 |
| 规范化装配快照最大字节 | 262,144 |

字符按 Unicode 码点计算，预算不包含固定系统提示和用户当前问题。

按消息 ID 倒序选取符合条件的最近消息，每条取前 500 字符，达到单会话额度后停止，最后恢复消息 ID 正序。最后一条允许按剩余额度截断。

多会话合计超预算时返回 `CONTEXT_TOO_LARGE`，避免某个显式选择的来源被静默跳过。文档证据按检索排名进入剩余预算。

消息指纹基于完整的可见投影正文、消息 ID、角色和来源会话 ID 计算。另记录实际入模字符区间与截取内容摘要。

### 3.5 检索和模型输入

文件及知识包展开所得授权版本集合构成唯一文档检索白名单。`rag/retrieval.py::retrieve`、xref、父节、重排和引用写入都必须受白名单限制。

没有文件及知识包时不得执行全库检索。会话来源可独立支持回答。没有任何有效证据时返回 `NO_EVIDENCE`。

逐轮使用独立提示构造，统一给文档证据与会话证据编号 `[1]...[n]`。模型仅能引用实际进入输入的编号。不得沿用现有 `rag/answering.py::build_answer` 对非校园 scope 一律标注个人资料的逻辑。

### 3.6 会话引用协议

现有 `MessageCitation.chunk_id/version_id` 是非空外键。会话引用独立存放在 `conversation_turn.assembly_json`。

| 引用 | `citation_id` | 持久化 |
|---|---|---|
| 文档 | 正整数，如 `91` | 保留现有 `message_citation` |
| 会话 | `s-{turn_id}-{citation_no}`，如 `s-501-2` | 快照中的引用映射 |

`citation_no` 为单条助手回答内唯一的正整数，文档与会话证据共用编号空间。快照 `citations[].no` 必须唯一，且必须指向实际进入模型的同编号 evidence。

同一证据在回答正文中被多次引用时复用同一编号，仅生成一条引用映射。由此保证 `s-{turn_id}-{citation_no}` 唯一确定一个会话引用。

会话引用公开 `title` 固定使用「会话资料」，不使用来源会话真实标题。`locator_text` 固定使用「会话消息」。

不得伪造文档、版本、chunk、负整数或空外键。

逐轮 POST 与历史 `message_view` 使用相同的判别联合，其中可见的会话引用类型如下。

```ts
type SessionCitation = {
  kind: "session"
  citation_id: `s-${number}-${number}`
  citation_no: number
  scope: "project"
  title: string
  source_conversation_id: number
  source_message_id: number
  role: "user" | "assistant"
  locator_text: string
  accessible: true
}
```

文档引用继续兼容原数字 ID 和原字段。新逐轮文档引用附 `kind:"document"`，旧数字引用缺少 kind 时按文档解释。

#### 引用详情

复用现有路径，不增加路由。

```http
GET /sources/s-501-2?project_id=12
```

1. 将路径参数按字符串接收，严格识别规范正整数或 `s-正整数-正整数`。格式错误返回 422。
2. 先验证目标 Turn、目标助手消息、目标会话与项目归属，再解析快照中已被实际引用的编号。
3. 先检查目标助手回答的整体实时投影，再检查被引用消息，核对冻结消息 ID、角色和摘要。

| 条件 | 返回 |
|---|---|
| 引用格式非法 | 422 `VALIDATION_ERROR` |
| 目标 Turn 不存在、项目错配、编号伪造或该编号未被引用 | 404 `NOT_FOUND` |
| 目标回答及被引用消息均可见且摘要一致 | 200，返回安全摘录 |
| 被引用消息失效或已掩码 | 200，返回 §3.6 定义的安全掩码 |
| 目标回答因其他已入模来源失效而整体掩码，即使当前会话引用仍可读 | 200，返回相同安全掩码 |

可读引用只返回仍可见的入模摘录和必要的定位信息。

```json
{
  "kind": "session",
  "citation_id": "s-501-2",
  "citation_no": 2,
  "scope": "project",
  "title": "会话资料",
  "source_conversation_id": 31,
  "source_message_id": 706,
  "role": "user",
  "quote": "我记录的申请时间是本周五。",
  "locator_text": "会话消息",
  "accessible": true,
  "masked": false
}
```

`quote` 仅返回快照所指向、当前仍可见的原始入模区间。

目标可见且引用身份合法时，若来源会话已删除、消息已掩码、内容摘要变化或目标回答整体掩码，则返回以下安全掩码。

```json
{
  "kind": "session",
  "citation_id": "s-501-2",
  "citation_no": 2,
  "accessible": false,
  "masked": true,
  "reason": "SOURCE_UNAVAILABLE",
  "quote": ""
}
```

禁止通过直接访问引用详情恢复已整体掩码回答的任何引用正文、标题、来源身份或定位信息。会话引用不写 `MessageCitation`、`RetrievalRecord` 或 `CitationClickLog`。

---

## §4 授权、幂等及短写事务 · 已确认（2026-12-30）

### 4.1 唯一判定顺序 · 已确认（2026-12-30）

通过请求基础语法、类型及字段约束验证后，逐轮业务严格执行以下顺序。

```text
① 鉴权、登录会话、工作区身份与代次
              ↓
② 查询本人已有幂等记录并裁决
   ├─ 指纹不符 → 409 MUTATION_KEY_CONFLICT
   ├─ 状态失效 → 409 MUTATION_KEY_INVALID
   ├─ 回执过期 → 409 MUTATION_KEY_EXPIRED
   ├─ 在途且无法确认结果 → 409 MUTATION_IN_PROGRESS
   └─ 有效成功回执或无已有记录
              ↓
③ 项目、目标会话归属、可见性与模式
   ├─ 不可见或归属错配 → 404 NOT_FOUND
   ├─ 模式不支持 → 409 CONTEXT_MODE_UNSUPPORTED
   └─ 准入通过
              ↓
④ 已有有效成功回执
   └─ 冻结依赖实时投影 → 200，结束
              ↓
⑤ 仅全新请求
   expected_revision → 来源授权 → 装配
   → 调模型前复核 → 生成 → 短写事务提交
```

**步骤①** 保留现有 401、403、`WORKSPACE_STALE` 和 `WORKSPACE_BUSY` 等身份与工作区拒绝语义。任何请求不得在未通过身份及工作区前置条件时查询或披露他人的幂等记录。

**步骤②** 严格按照 `(actor.user_id,"conversation.turn",client_request_id)` 查询已有记录，使用请求路径及查询参数构造 `target`，不依赖目标会话必须存在才能计算业务指纹。

`core/idempotency.py::_judge_existing` 按以下顺序裁决已有记录。

```text
业务指纹 → status → expires_at → result_json → 在途
```

指纹冲突、状态失效和过期必须先于项目或目标会话不可见的 404，以及模式不支持的 409。不得提前调用会直接抛出 404 的 `_owned()` 覆盖上述裁决。

步骤②仅进行只读探测和已有回执裁决。没有已有记录时不提前持久化 claim，不在模型调用期间占用写事务。

**步骤③** 对通过步骤②的请求验证目标项目、会话实际归属、删除状态和 `context_mode`。已有成功回执不得绕过此步直接返回缓存结果。

**步骤④** 有效成功回执通过目标准入后，按 §4.3 对原 Turn 实时投影。跳过 `expected_revision` 比较、当前候选解析、重新检索、模型配置准入、生成限流及模型调用。

**步骤⑤** 仅全新请求执行项目版本前置条件及本轮生成。短写事务内重新刷新身份，检查并发期间出现的同键回执，重新验证目标和来源。若并发方已成功，执行步骤②～④的裁决与投影，不再提交第二组业务数据。

真正的数据库 `claim()` 与 `finish()` 同属最终短写事务。没有成功结果的拒绝路径不保留 claim 行。

该顺序专用于 `conversation.turn`，与 §4.5 的 B06 隐私失效裁决一致。`project.sources.replace` 继续保留独立的来源先复核规则。

### 4.2 五个授权检查点

| 时点 | 检查与执行 |
|---|---|
| 装配前 | 刷新身份、会话、工作区、项目、revision、全部来源及版本 |
| 调模型前 | 复核实际输入、证据指纹、消息清单、当前授权和模型配置，冻结普通值 |
| 提交前 | 在短写事务内重新取得锁，复核身份、回执、项目版本、来源、实际证据及引用 |
| 重放前 | 按冻结快照核对当前可见性与完整性，不重新装配 |
| 历史读取 | 使用与重放一致的可见性投影 |

向远程 embedding、重排或生成组件发送资料前完成对应授权。外部调用不得持有写事务。

`conversations/snapshots.py::fresh_context` 已强制 legacy。提取可共用的身份刷新部分，分别执行模式门禁，不移除 `require_legacy_context()`。

### 4.3 重放与历史读取统一投影 · 已确认（2026-12-30）

有效成功回执不重新执行生成。

下表假设请求已经通过鉴权及工作区前置条件，回执为 active、未过期且业务指纹匹配。目标可见性仍须按 §4.1 步骤③独立复核。

| 提交后的变化 | 重放结果 |
|---|---|
| 项目改名、挂载调整或 revision 前进 | 200，同一 Turn 与消息 ID |
| default 出现新版，原冻结版本仍有效 | 200，继续展示原冻结证据 |
| 实际入模的原 fixed 或 default 版本被撤回、删除或失去权限 | 200，目标助手回答整体掩码 |
| 来源会话新增消息 | 200，核对原冻结消息，不重新选取消息窗口 |
| 实际入模的来源会话被单独删除 | 200，目标助手回答整体掩码 |
| 实际入模的来源消息被掩码、删除或摘要变化 | 200，目标助手回答整体掩码 |
| 未被模型引用但实际进入模型输入的依赖失效 | 200，目标助手回答整体掩码 |
| 仅被选择、实际未入模的独立来源失效 | 200，隐藏该来源元数据，其他依赖有效时不遮蔽回答 |
| 目标会话已普通删除，或原目标真实归属发生变化 | 已有回执仍有效且指纹匹配时返回 404 `NOT_FOUND` |

若调用者修改请求中的项目或会话目标造成业务指纹不匹配，应在步骤②返回 `MUTATION_KEY_CONFLICT`。不得将其误判为同一目标通过准入后的 404。

`used=true` 表示该来源的实际内容进入本次模型输入，包括最终未被引用的输入。

对于实际使用的知识包，按原冻结的完整成员集合复核。任一成员撤权导致该包失效，即使该成员没有单独出现在最终引用列表中，目标回答仍须掩码。

对 `used=false` 的独立来源，只隐藏其失效元数据，不因该项单独失效而遮蔽仍可证明安全的回答。

投影不得按最新版本、当前项目 revision 或来源会话最新 `last_message_at` 重新装配。快照缺失、格式未知或完整性不足时采取保守遮蔽。

投影核对原冻结版本、包成员版本、实际证据、实际消息 ID、角色、内容摘要及当前可见性。不重新执行 `default/fixed` 选版，也不要求 pack 当前候选摘要与原值相同。

掩码后仍保留助手消息的身份和原回答状态。

```json
{
  "id": 802,
  "role": "assistant",
  "request_id": "turn-20261230-0001",
  "content": "",
  "answer_status": "answered",
  "reason_code": "OK",
  "created_at": "2026-12-30T08:00:00Z",
  "citations": [],
  "feedback": null,
  "masked": true,
  "mask_reason": "SOURCE_UNAVAILABLE"
}
```

同时返回 `context=null`，不泄露原始来源、未使用证据、检索片段或消息定位信息。原用户消息按目标会话归属展示。

**普通撤权与 B06 隐私清理**

普通来源撤回、个人文件单独删除、来源会话单独删除均不主动失效已成功提交的 `conversation.turn` 回执，按上述实时投影返回。

`POST /privacy/delete-request` 保留 B06 隐私清理契约。清理事务推进工作区代次，并将本人相应旧 `MutationRecord` 置为 `invalidated`。

- 使用旧工作区代次请求，步骤①返回 409 `WORKSPACE_STALE`。
- 使用当前代次、原键及相同业务内容，步骤②返回 409 `MUTATION_KEY_INVALID`，即使目标会话已被清理。
- 使用当前代次、原键及不同业务内容，步骤②返回 409 `MUTATION_KEY_CONFLICT`。
- 使用当前代次、全新键访问已被清理的目标会话，步骤③返回 404 `NOT_FOUND`，不产生 claim。
- 普通 `delete_conversation` 删除目标会话且旧回执仍有效时，原键重放通过步骤②后在步骤③返回 404 `NOT_FOUND`。

不得通过删除快照、会话不可见或归属查询失败覆盖已冻结的旧键失效裁决。

依据为 `backend/app/core/idempotency.py::_judge_existing`、`backend/app/agent/runtime.py::run_agent`、`backend/tests/test_privacy_invalidation.py::test_f1_agent_run_key_bound_to_cleaned_conversation_is_409`。另见 [B06-01 §2.1](../../superpowers/plans/2026-11-17-B06-01隐私失效与账户状态冻结.md) 与 `privacy/routes.py::_invalidate_mutations`。仍可访问的历史消息继续按实时权限投影。

### 4.4 事务及并发

现有 `send_message()` 先提交用户消息，`_insert_assistant_if_absent()` 可能保存失败助手消息，不能直接用于逐轮成功事务。

**统一锁序 L1**

```text
用户写入域
→ User、UserSession 与工作区绑定
→ Project（按 ID 升序）
→ 目标及来源 Conversation（按 ID 升序）
→ School、Document、DocumentVersion（按 ID 升序）
→ 实际 Message、DocumentChunk、DocumentSection
```

- 清洁写事务入口复用 `db_locks.enter_user_write_tx()` 或 `projects.service.write_transaction()`，只进入一次。
- SQLite 使用 `BEGIN IMMEDIATE`。PG 使用已有用户事务锁和相关行锁。
- 发布、撤权、来源替换和会话写入遵循兼容锁序。成员集合存在新增竞争时还需协调父记录锁，锁后重新枚举。
- 模型返回后，在短写事务内重新执行幂等裁决。若并发方已提交，放弃当前生成结果并走统一重放投影。
- 同一事务完成 `claim`、两条消息、合法引用、检索记录、Turn 快照、会话更新时间及 `finish`。任一步失败整体回滚。
- `Agent.confirm_action` 保留其原有 claim-first 专用事务，不在已 claim 的会话中调用会主动 rollback 的清洁写入口。

**同一会话不同请求的并发**

允许不同 `client_request_id` 使用相同项目 revision 同时装配。逐轮发送不自动读取目标会话历史，因此无需因另一轮成功而使本轮失效。

提交时锁定目标会话，按实际提交顺序分配消息 ID。每对消息先 user 后 assistant，历史按 `Message.id ASC` 稳定展示。时间使用 UTC，新的 `last_message_at` 至少为原值加一微秒，保证严格递增。

若另一轮修改的是本轮显式选择的来源会话，导致新发送的时间版本或消息清单变化，本轮提交前返回 `SOURCE_UNAVAILABLE`。

**一次提交的保证范围**　数据库保证同一键只产生一组成功业务结果。无长事务、无持久失败占位的设计仍可能发生跨进程重复上游调用，可使用进程内有界在途保护缓解。已经发送至模型的内容无法通过数据库回滚撤回。

### 4.5 O-001、O-002 跨接口边界

#### O-001 引用和反馈

`GET /sources/{citation_id}`、`POST /messages/{message_id}/feedback` 接收项目查询参数。

从引用或消息反查真实会话，再验证用户、项目、删除状态和可见性。显式错配统一 404。只有当前可见的逐轮助手回答允许提交用户反馈。掩码回答拒绝新增反馈。归属校验或可见性检查失败时，不写入反馈或点击记录。

逐轮反馈仅供本人在目标消息中查看，暂不纳入 legacy 校园管理处理队列、统计及评测候选。

#### O-002 Agent

| 调用 | 冻结规则 |
|---|---|
| `POST /agent/runs` | 使用 `?project_id=p`，关联会话时校验实际归属。显式项目但无会话返回 422 |
| 未绑定会话的旧 run | 不带项目参数，保持原行为 |
| `POST /agent/actions/{id}/confirm` | 从 Action → Run → Conversation 反查实际项目及用户，确认和重放都复核 |
| cancel、actions 列表 | 显式项目仅允许操作或列出可证明归属的记录。未绑定操作不得借项目参数认领 |
| 可见 per_turn 关联任务 | 创建、确认及重放统一 409 `CONTEXT_MODE_UNSUPPORTED` |
| 显式项目错配 | 在返回任何缓存结果前拒绝，404 `NOT_FOUND` |

`agent.run` 原 `payload_key={"message","conversation_id"}`，target 为空。`agent.confirm` 原 `payload_key={"action_id","preview_hash"}`，target 为 `agent_action:{id}`。项目参数仅做实际资源归属校验，保持两个旧动作的指纹形状。

旧键与新显式项目调用在指向同一真实归属时可兼容命中。回执中的 run ID、action ID 必须与当前用户和真实关联一致。

保留 Agent 既有可见 per_turn 会话的 409 门禁及显式项目归属校验。对已清理或不可见的来源会话，不得提前抛出来源 404 覆盖已有键的指纹及失效裁决。

已有旧键同内容且失效返回 `MUTATION_KEY_INVALID`，异内容返回 `MUTATION_KEY_CONFLICT`。全新 run 键关联已删会话返回 `NOT_FOUND`，原先等待用户确认的 action 保持 `ACTION_CONTEXT_UNAVAILABLE`。

`agent.confirm` 继续遵循原 claim-first 和锁后刷新回执规则。任何缓存结果返回前均须完成对应的当前归属检查。

依据为 `agent/runtime.py::{run_agent,_visible_conversation,_ensure_action_context,confirm_action}`、`tests/{test_agent_confirm,test_privacy_invalidation}.py`。

---

## §5 失败无写入与 O-003 撤权清理 · 已确认（2026-12-30）

### 5.1 逐轮失败无写入

涵盖校验失败、越权、撤权、版本冲突、无证据、生成超时或报错、非法引用、并发失败及事务异常。

| 表或对象 | 失败请求不得造成的变化 |
|---|---|
| `conversation` | `title`、`last_message_at`、`scope`、`project_id`、`context_mode`、`deleted_at` 不变 |
| `message` | 不新增 user、assistant、pending、refused、error 占位，不修改旧消息 |
| `conversation_turn` | 不新增、不覆盖快照 |
| `message_citation`、`retrieval_record`、`citation_click_log` | 不新增引用、检索结果或点击 |
| `project`、`project_source` | revision、更新时间及挂载行不变 |
| `mutation_record`、`retrieval_ticket_use` | 不残留 claim、空回执、成功结果或票据消费 |
| `feedback`、`agent_run`、`agent_action` | 不产生反馈或 Agent 记录，不改变已有 action |
| `study_plan`、`study_task`、`task_event`、`sync_op_log` | 不新增或更新学习业务 |
| `audit_log`、`eval_candidate`、知识及 Wiki 表 | 不产生逐轮失败相关业务写入 |

独立会话创建、用户主动修改挂载及撤权事务已经成功的效果不计入失败请求。限流计数和无敏感信息的运行日志单独核对。

仅 `answered` 且通过全部验证的结果构成成功 Turn。refused、clarify、error、cancelled 均不生成逐轮记录。

### 5.2 O-003 写入点矩阵

`project_source` 只记录挂载意向，不授予访问权限。已明确撤回、删除的来源在同一业务事务内**物理删除对应意向**。

定义清理函数接收受影响的真实文档、版本、批次和会话身份集合，先完整解析受影响项目，再按 L1 加锁。不得根据客户端提供的引用列表决定清理范围。

| 写入点 | 物理删除范围 | revision | 事务与审计 | 测试 |
|---|---|---|---|---|
| `knowledge.service.withdraw_version` | 该版本对应 file 意向、包含该成员的整包意向，含 fixed | 每个实际受影响项目 +1 | 纳入 L1，保留 `version.withdrawn` | C01 |
| `knowledge.service.publish_version(replaces)` | 被置为 withdrawn 的旧版本及所在 pack | 每项目 +1 | 纳入 L1，保留 `version.published` 及 replaced IDs | C02 |
| `knowledge.service.delete_personal_document` | 本人被删文档所有版本的 file 意向及关联包意向 | 每项目 +1 | 复用已有外层写事务，保留 `personal.deleted` | C03 |
| `privacy.routes._delete_request` | 清理范围对应的个人文件及被删除会话意向，处理其关联包 | 每项目 +1 | 复用隐私写事务及 `privacy.delete`，同步失效旧键、递增 generation | C04 |
| `admin.routes` 下架及替换发布 | 委托上述校园服务清理 | 不重复递增 | 不再另起提交或重复审计 | C05 |
| `conversations.service.delete_conversation` | 所有引用该会话的 session 意向 | 每项目 +1 | 改用 L1，记录最小删除审计 | C06 |

**共同约束**

- 一次业务事务无论清理多少条意向，同一项目只递增一次，并更新 `updated_at`。未删除任何意向的项目不递增。
- 发生事务异常时，来源状态、项目意向、revision 和审计全部回滚。
- 校园来源操作须处理全部实际受影响的合法项目，不能只扫描管理员自己的临时选择。
- 单纯发布新版且未撤回旧版时，不删除仍有效的 fixed 意向。旧 default 在新发送时要求刷新确认。
- `replaces` 已明确使旧版进入 `withdrawn`，fixed 同样失效，禁止自动跟随新版。
- 日期到期、临时学校不可用、适用条件变化等动态失权首先由读取及装配实时拒绝，不在只读请求中隐式删除数据。
- 现有 `test_projects.py` 通过直接修改 ORM 状态模拟撤回后仍存在挂载行，继续用于证明读取端独立防御。另加正式撤权接口测试证明生产写入路径会物理清理。

### 5.3 0016 存量残留

`0017_turn_context` 只建立结构，不清理存量业务行，不自动递增项目 revision。

由 Delta 负责实现受控的存量挂载核查与按需修复，Echo 负责合成副本恢复及修复前后核对。建议在既有项目服务中提供可显式调用的维护函数，支持只读预览和明确执行，不增加公开 HTTP 路由。

仅清理可证明永久删除、撤回或归属失效的残留。证据不足的历史项保持隐藏并列入核查结果。执行修复前备份，修复按 L1、每项目一次 revision 及最小审计规则进行。

---

## §6 存储、迁移与恢复 · 已确认（2026-12-30）

### 6.1 单迁移、单新增表

```text
backend/migrations/versions/0017_turn_context.py

revision      = "0017_turn_context"
down_revision = "0016_project"
```

| `conversation_turn` 字段 | 类型与约束 |
|---|---|
| `id` | Integer PK |
| `owner_id` | Integer NOT NULL，FK `user.id` ON DELETE CASCADE |
| `project_id` | Integer NOT NULL，FK `project.id` ON DELETE RESTRICT |
| `conversation_id` | Integer NOT NULL，FK `conversation.id` ON DELETE CASCADE |
| `client_request_id` | String(64) NOT NULL |
| `project_revision` | Integer NOT NULL，CHECK ≥ 1 |
| `user_message_id` | Integer NOT NULL UNIQUE，FK `message.id` ON DELETE CASCADE |
| `assistant_message_id` | Integer NOT NULL UNIQUE，FK `message.id` ON DELETE CASCADE |
| `request_hash` | String(64) NOT NULL |
| `assembly_version` | Integer NOT NULL，初始为 1 |
| `assembly_json` | Text NOT NULL，UTF-8 最大 262,144 字节 |
| `assembly_hash` | String(64) NOT NULL |
| `created_at` | DateTime NOT NULL，UTC |

**约束与索引**

- `UNIQUE(owner_id,client_request_id)`。
- `CHECK(user_message_id <> assistant_message_id)`，摘要长度与装配版本 CHECK。
- 索引 `(conversation_id,id)`、`(project_id,id)`。
- 保留原 `uq_message_assistant_request`。
- 提交时核对两条消息的目标、所有者、角色、请求号和顺序。
- 不对来源文档、版本、chunk 或来源消息建立会导致历史快照随资源撤权消失的级联外键。
- 应用层禁止普通 UPDATE、覆盖和单条业务删除 Turn。仅允许成功插入及受控生命周期清理。
- 项目存在成功 Turn 时阻止单独硬删除。整库重置按外键逆序先清理相关 Turn，覆盖 `db/seed.py::reset_demo_data`。

不可变约束采用应用层写入封装、ORM 更新拒绝、摘要校验以及测试共同保证。直接 SQL 篡改不在应用层约束的防护能力内，检测到快照不一致时应遮蔽内容。

### 6.2 ContextAssembly v1

`assembly_json` 使用有版本的严格结构。以下为字段规范，摘要值以占位描述表示。

```json
{
  "schema_version": 1,
  "workspace_id": "<uuid>",
  "generation": 7,
  "project_id": 12,
  "conversation_id": 36,
  "project_revision": 4,
  "sources": [
    {
      "kind": "file",
      "source_id": "28",
      "version": "73",
      "mode": "fixed",
      "resolved_version_ids": [73],
      "used": true
    },
    {
      "kind": "session",
      "source_id": "31",
      "version": "2026-12-29T08:00:00Z",
      "mode": "default",
      "used": true
    }
  ],
  "documents": [
    {
      "document_id": 28,
      "version_id": 73,
      "version_no": 2,
      "build_id": 73,
      "version_hash": "<sha256>",
      "document_hash": "<sha256>"
    }
  ],
  "evidence": [
    {
      "kind": "document",
      "no": 1,
      "version_id": 73,
      "chunk_id": 908,
      "section_id": 42,
      "matched_chunk_ids": [908],
      "fingerprint": "<sha256>",
      "input_hash": "<sha256>"
    },
    {
      "kind": "session",
      "no": 2,
      "conversation_id": 31,
      "message_id": 706,
      "role": "user",
      "message_hash": "<sha256>",
      "start": 0,
      "end": 13,
      "input_hash": "<sha256>"
    }
  ],
  "citations": [
    {
      "no": 1,
      "kind": "document",
      "citation_id": 91
    },
    {
      "no": 2,
      "kind": "session",
      "message_id": 706
    }
  ],
  "input_order_hash": "<sha256>",
  "prompt_version": "turn-evidence-v1",
  "model": {
    "provider": "mock",
    "model_name": "mock-extractive-v1"
  }
}
```

**快照完整性与最小化**

- pack 来源必须包含完整的 `resolved_version_ids` 和原成员集合摘要。
- session 来源通过 `evidence` 记录实际选中的消息集合。会话引用 ID 由外层 Turn ID 与 `no` 确定性生成。
- 文档记录包含所有实际依赖版本及使用中的完整包成员。`matched_chunk_ids`、父节和必要片段范围参与证据摘要。
- `input_order_hash` 覆盖实际入模编号、顺序、裁剪范围和输入摘要。
- `request_hash` 与已有幂等算法一致。装配摘要使用规范化 JSON、UTF-8 和 SHA-256。证据摘要复用 `rag/retrieval.py::{row_digest,evidence_digest}` 和 `conversations/snapshots.py::evidence_fingerprint`。
- 禁止持久化来源正文副本、会话全文、完整 prompt、API Key、登录令牌及原始模型网络请求。
- 超出快照上限整体拒绝，不裁掉完整性检查所需字段。
- 快照版本未知、损坏、证据行缺失或摘要不符时，禁止通过快照恢复正文。

### 6.3 隐私生命周期与管理排除

| 动作 | 处理 |
|---|---|
| 普通目标会话软删除 | 保留原消息及 Turn 快照，所有普通读取入口拒绝访问 |
| 单独删除被引用的来源会话或文档 | 原 Turn 保留，实际入模的依赖失效时按 §4.3 掩码 |
| 隐私清理 conversations | 会话保持现有软删除策略，显式删除对应 Turn 快照，撤销相关回执，清理 session 意向 |
| 隐私清理 personal_documents | 清理文档及意向，保留未删除目标会话的无正文快照供遮蔽判断，旧回执按 B06 失效 |
| 工作区 demo 重置 | 清理 Turn、消息、意向及相应回执，保留原用户和既有重置身份规则 |
| 隐私导出 | 保持 `privacy/routes.py::_EXPORT_TOP_LEVEL` 既有完整键集，当前共 14 键。不得新增 Turn、装配快照、摘要或 citations 导出字段 |

以下 14 个键构成现有顶层完整键集。

```text
exported_at
profile
plans
tasks
focus_sessions
checkins
personal_documents
conversations
messages
course_meetings
grade_attempts
academic_import_batches
track_targets
personal_wiki_pages
```

`conversations[]` 保持 `{id,scope,title,created_at}`，scope 使用统一投影。

`messages[]` 保持 `{conversation_id,role,content,created_at}`，助手正文由当前安全投影取得。失效回答导出空正文。

验收以精确键集相等及逐节字段白名单为准，不以顶层数量相等替代。以源码中实际执行的键集检查为依据。

以下管理查询和点击记录都要求 `Conversation.context_mode=="legacy"` 且 `scope=="campus"`。

- `admin/routes.py` 的消息及反馈列表、详情、修改。
- `knowledge/service.py::admin_overview` 的待处理反馈及会话计数。
- `admin/rag_metrics.py::_cohort` 的回答、反馈、引用、点击及知识缺口统计。
- `admin/eval_candidates.py` 的候选创建、来源解析及 `_visible_answer`。
- `knowledge/service.py::get_source` 的点击日志写入。

旧 `per_turn + campus` 同样排除。`retract_candidates_for_user` 保持按所有者清理全部既有派生记录，不能因新增展示过滤遗漏旧的异常关联记录。

### 6.4 迁移准入及关联变更清单

| 项目 | 基线 | 0017 预计 |
|---|---:|---:|
| 唯一 head | `0016_project` | `0017_turn_context` |
| 迁移文件数 | 16 | 17 |
| 业务表数 | 47 | 48 |
| conversations 单方法声明 | 13 | 14 |
| GET | 56 | 56 |
| POST | 42 | 43 |
| PATCH / DELETE / PUT | 10 / 6 / 5 | 10 / 6 / 5 |
| 单方法总数 | 119 | 120 |
| 挂载方法与路径组合 | 121 | 122 |

文件 GET/HEAD 双方法路由继续保留。引用详情扩展已有路径的参数解析，不增加挂载数量。

**准入代码**

- `core/schema_contract.py` 追加版本、更新 `HEAD_TABLE_COUNT`、追加新指纹。
- `core/migrations.py` 追加 `REV_0017`，更新 `_check_pg_only`、旧约束适用范围、Turn CHECK 验证及布局检查。
- 推荐从 `APPROVED_REVISIONS` 中的版本位置推导适用范围，分别覆盖 0011 起的 PG 专属对象、0014 起的历史约束、0016 起的项目约束、0017 起的 Turn 约束。保留 0014 与移除社区后结构的区别。
- 保留 SQLite/PG 的专属验证、工作区绑定和已冻结迁移文件。

0016 结构指纹保持不变。

```text
e81df1291688a6f82d6127b1d2938e495d1720b63b485f74fe52edb885f08668
```

0017 指纹必须在实施后通过 `_schema_fingerprint(_reference_schema(REV_0017))` 实测取得。

**随 head 变化的断言清单**

| 检查对象 | 必须调整或复核 |
|---|---|
| `test_schema_admission.py` | 47 表、已绑定版本集合、0016 升级及身份保留 |
| `test_schema_migrations.py`、`test_transaction_migrations.py`、`test_database_lifecycle.py` | head、表数、链、备份及事务恢复 |
| `test_academic_migrations.py` | 完整链、表数、`NEW_TABLES`、结构差集 |
| `test_academic_calendar.py`、`test_academic_source_provenance.py`、`test_academics_graduation.py` | head、前驱、表集合及结构回退 |
| `test_m2b_migrations.py`、`test_m3b_notifications_and_calendar.py`、`test_m3d_migrations.py`、`test_m4b_migrations.py` | 新 head、表数、PG 版本列长度 |
| `test_tracks_migration.py`、`test_task_mutations.py`、`test_privacy_invalidation.py` | head、链、文件白名单、表数 |
| `test_remove_community_migration.py`、`test_project_migration.py`、`test_conversation_lifecycle.py` | 当前 head 断言与历史冻结断言分开 |
| `test_route_inventory.py` | AST 模块数、方法分布、实际挂载及退役路由 |
| `test_academics_timetable.py` | `MIGRATION_SHA256` 追加新文件，复核受保护测试摘要和定义计数 |

基线 `EXISTING_TEST_SHA256` 保护 17 个文件、333 个测试定义。下列六个文件包含随 head 变化的断言。

```text
test_academic_migrations.py
test_database_lifecycle.py
test_privacy_invalidation.py
test_schema_migrations.py
test_task_mutations.py
test_transaction_migrations.py
```

实施时只更新实际变更文件的审核后摘要，在同一 PR 提交。保持 17 个文件及 333 个定义，不通过删除负例、降低断言或修改定义计数消除失败。新增测试放独立文件。

#### 受保护源码与模型约束 · 已确认（2026-12-30）

`backend/tests/test_privacy_invalidation.py::test_c4_frozen_invariants_hold_with_approved_migrations` 包含独立于 `EXISTING_TEST_SHA256` 的冻结约束。

**1. INVARIANTS 文件摘要**

基线冻结七项摘要，其中五项保护源码及测试文件。

```text
backend/app/core/idempotency.py
backend/app/core/database_lifecycle.py
backend/app/core/errors.py
backend/app/core/db.py
backend/tests/conftest.py
```

另外两项保护迁移文件。

```text
backend/migrations/versions/0001_baseline.py
backend/migrations/versions/0002_transaction_foundation.py
```

0017 保持上述文件字节及已有摘要不变。逐轮幂等适配使用现有函数及新服务层封装。新增测试辅助放在独立测试支持文件中，不写入 `conftest.py`。

**2. 模型 AST 与新增白名单**

当前实际断言如下。

| 常量 | 0016 实际值 | 0017 要求 |
|---|---:|---|
| `OLD_MODEL_CLASSES` | 21 个逐类源码摘要 | 保持名称、顺序及源码摘要 |
| `OLD_TABLES` | 21 张 | 保持原集合及结构投影断言 |
| `NEW_MODEL_CLASSES` | 26 个唯一类名 | 追加 `ConversationTurn`，共 27 个 |
| `models.py` 顶层 ORM 类 | 47 个 | 48 个 |

旧类 `Conversation`、`Message`、`MessageCitation`、`MutationRecord` 等不得添加 relationship、字段或修改类内源码。`Project`、`ProjectSource` 位于现有新增模型白名单中，本阶段同样无需改写其已有结构。

新增 ORM 定义集中放入独立 `ConversationTurn` 类。引用既有模型通过新类外键及服务层显式查询完成。

**3. 迁移文件白名单**

下列断言同步追加 `0017_turn_context.py`。

- `test_privacy_invalidation.py` 的迁移文件名精确集合。
- `test_academics_timetable.py::MIGRATION_SHA256`。
- `test_tracks_migration.py` 等现有迁移集合断言。

不修改 0001～0016 迁移文件及其冻结摘要。

**4. 摘要更新边界**

修改 `test_privacy_invalidation.py` 中的新模型类白名单和迁移文件名集合后，同 PR 更新 `test_academics_timetable.py::EXISTING_TEST_SHA256` 对该测试文件的实际摘要。

不得改写 `INVARIANTS` 中的旧文件摘要、删除旧类 AST 验证、放宽模型集合断言或更改 17 文件、333 定义的验收基线。

#### 文档及恢复工具

同步更新 `README.md`、`docs/部署与恢复手册.md`、`deploy/CLOUD-HANDOFF.md`、`docs/folio/CONTRACTS/schema-admission.md` 及 `deploy/scripts/backup.sh`。

`backup.sh` 验证 0017 备份时使用以下默认值。

```text
EXPECTED_HEAD=0017_turn_context
EXPECTED_TABLES=48
```

`--verify-restore` 必须继续实际检查恢复后的版本和表数。旧备份验证显式指定对应旧预期，不放宽检查。

### 6.5 降级阻断与恢复

- `downgrade()` 在任何 DDL 前检查 Turn 行、专属回执和 0016 无法兼容的逐轮数据。
- 存在上述数据时明确拒绝降级，不提供自动删除快照、压平项目或强制回退路径。
- 仅无专属数据时允许结构性回退到 0016，并验证原结构指纹、已有行及外键。
- 0016→0015 原始降级会删除项目、来源及模式。保持 0016 文件冻结，明确该过程无法无损保留项目语义。
- 生产恢复使用升级前一致备份恢复至独立新路径，核对所有者、工作区、generation、demo、项目、挂载、会话、消息、来源文件及哈希。明确旧备份之后新增数据的损失区间。
- 禁止修改 `alembic_version` 伪造恢复成功。

O-004 以合成 SQLite 副本验证为本阶段前置。PG 实库与容器恢复分别保留 O-013、O-014，不宣称已实测。

---

## §7 前端适配 · 已确认（2026-12-30）

### 7.1 类型及调用

- `api/types.ts` 将 `Conversation` 区分为 legacy 三值与 `per_turn + project`。
- `api/projects.ts::createProjectConversation` 固定发送 `scope:"project"`，`findConversationProject` 保留旧深链定位能力。
- `AssistantPage.vue` 分离旧范围选择状态与逐轮模式。`loadMessages`、`openConversation` 及初始化不再将 `project` 强制转换为旧三值联合。
- 新增 `sendTurn()`、Turn 及两类 Citation 类型。
- `SourceDrawer.vue`、`AppShell.vue::panelCitation`、`AssistantPage.vue::openSource` 和查询参数监听支持数字及 `s-{turn_id}-{no}`，不得统一调用 `Number()`。
- 会话引用只展示安全摘录及可读消息定位，不显示 PDF 阅读按钮。
- 反馈及 Agent 调用点显式传递已验证的项目归属。

### 7.2 状态隔离

按 `workspace_id / generation / project_id / conversation_id` 隔离本轮选择、会话固定、`only_selected` 偏好、草稿、在途请求及重试信息。新会话使用唯一临时槽，创建成功后迁移至真实会话 ID。

项目默认来源限当前项目共享。候选缓存另绑定来源身份及版本。

前端须修正以下状态隔离问题。

- `turnItems` 全局持久化。
- `onlySelectedByProject` 作用域过宽。
- `dropEverywhere()` 跨会话移除固定项。
- `"new"` 临时槽复用。
- `optionCache` 缺少项目、版本及代次。
- `resetLocal()` 未清理全部缓存。
- 项目及会话切换后迟到响应覆盖当前视图的风险。

旧缓存缺少完整归属时不自动迁入新发送清单。工作区代次变化清除旧状态，防止隐私清理后重新展示。

### 7.3 发送、离线与重试

**先确定模式，再决定离线路径。**

| 情形 | 行为 |
|---|---|
| 已确认 legacy | 保留原发送、流式、桌面与 Agent 能力 |
| 在线 per_turn | 等待项目默认写入完成，校验 revision 及最终清单，调用 `/turns` |
| 项目新会话 | 在线创建 `scope=project` 会话，迁移临时状态，再发送 |
| per_turn 离线或模式未知 | 拒绝，不进入 BM25、分体协议、旧五入口或离线写队列 |
| 有效 200，包括 masked | 按 Turn 和消息 ID 对账，禁止重复追加 |
| 404、422、确定性业务 409 | 保留草稿，展示修订要求。用户修正后可用新请求 ID |
| `MUTATION_IN_PROGRESS` | 保留原 ID 并等待对账 |
| 网络中断、超时、结果未知 | 保留原始请求及 ID，优先使用同一 POST 对账 |
| 来源列表降级或尚未取得有效 revision | 禁止发送，保持草稿及安全的已选状态 |

**请求 ID 裁定**　只在确定性拒绝后修正重发，或网络未知后明确放弃原请求并发起独立新轮次时，允许更换请求 ID。网络未知的普通重试必须复用原 ID，禁止自动换键。

遇到 `REVISION_CONFLICT` 或 `SOURCE_UNAVAILABLE` 时，客户端通过以下步骤刷新版本。

1. `GET /projects/{p}/sources` 取得当前项目 revision 和仍有效的挂载意向。
2. `GET /projects/{p}/context-options` 通过 `kinds`、标题搜索 `q` 及分页重新取得当前授权候选和实际 version。
3. 对比原选择与刷新结果。旧 default 仍可读但版本已前进时，提示用户确认新版。已撤回、删除或不可访问的选择不得自动恢复。
4. 用户确认后，通过 `PUT /projects/{p}/sources` 更新需要持久化的项目默认项，提交最新 `expected_revision` 和完整确认清单。
5. 使用 PUT 返回的新 revision 构造全新逐轮请求。需要修改请求正文或来源时生成新 `client_request_id`。

禁止根据已隐藏项、旧候选缓存、标题相似性或仅有文档 ID 自动替换版本。禁止在刷新失败时回退到全库检索。

结果未知的原请求继续使用原请求 ID 和原业务输入对账，不因刷新发现新版而自动生成第二轮。

已经成功的旧请求不会因为 revision 前进而返回 `REVISION_CONFLICT`。

成功后只清除本次已提交的正文及本轮选择，不清除发送期间新输入的内容。会话固定及项目默认继续保留。确定性失败和未知结果均保留草稿。

---

## §8 验收测试矩阵 · 已确认（2026-12-30）

所有新增测试使用合成数据、独立数据库连接、可控并发屏障和可记录调用次数的模型替身。

### 8.1 P1 专项验收

| ID | 场景 | 必须断言 |
|---|---|---|
| R01 | 成功后项目 revision 前进，原键重放 | 200，同一 Turn/消息 ID，未重新生成 |
| R02 | 成功后 `used=true` 的冻结文件版本撤回或单独删除 | 200，同一 Turn 与消息 ID，原助手回答掩码、引用为空、无新增业务数据 |
| R03 | 成功后来源会话追加消息 | 200，仍展示原冻结输入，不重新读取最新窗口 |
| R04 | 成功后 `used=true` 的来源助手消息被掩码 | 200，目标助手回答同步掩码，不重新生成 |
| R05 | 同键修改正文、目标、来源或 mode | 409 `MUTATION_KEY_CONFLICT` |
| R06a | 隐私清理 conversations 后，使用当前工作区代次、原键及原业务内容 | 409 `MUTATION_KEY_INVALID`，即使目标会话已删除，仍为零写入 |
| R06b | 同一隐私清理场景，使用原键但改变业务内容 | 409 `MUTATION_KEY_CONFLICT`，指纹裁决先于失效状态及目标 404 |
| R06c | 同一隐私清理场景，使用全新键访问已删除目标会话 | 404 `NOT_FOUND`，不存在新 claim 行 |
| R07 | 普通删除目标会话，原回执仍为 active，使用原键及原内容重放 | 404 `NOT_FOUND`，不重新生成 |
| R08 | 单独失效的来源仅被选择且 `used=false`，其他实际依赖有效 | 200，隐藏失效来源元数据，保留原回答可见性 |
| A01 | 三种 0016 旧 per_turn 创建回执分别以新 `project`、旧三值或省略 scope 重放 | 命中原会话并统一投影，无新增 |
| A02 | 旧创建键修改标题、模式或有效项目目标 | 409 `MUTATION_KEY_CONFLICT` |
| A03 | 旧创建键已 invalidated | 同内容 409 `MUTATION_KEY_INVALID` |
| A04 | legacy 三值及无旧回执的 per_turn 旧形状 | legacy 精确匹配，新旧形状非法组合 422 |
| S01 | 仅 session 回答及混合文档、session 回答 | 独立引用标识正确，无伪造文档外键 |
| S02 | 实际入模的来源会话单独删除 | 历史及重放 200 + 掩码，合法详情返回安全掩码 |
| S03 | 来源消息内容变化、掩码或物理删除 | 旧证据不可恢复，不泄露原文 |
| S04 | 引用编号伪造、跨项目、未引用证据 | 404，无正文和点击写入 |
| S05 | 隐私导出包含逐轮历史 | 顶层键集与冻结的 14 键逐键相等，各节精确字段与原白名单一致，无 Turn、快照、引用或摘要泄露 |
| S06 | 目标回答因其他实际入模来源失效而掩码，直接读取仍可读的会话引用 | 返回安全掩码，不泄露会话 ID、消息 ID、标题、定位或正文 |
| V01 | default 对应文件仍可读，但出现新版 | GET 隐藏旧意向，PUT 和原 PUT 键重放均 409 `SOURCE_UNAVAILABLE`，GET 不改 revision |
| V02 | 同样发布新版但旧 fixed 仍有效，随后正式替换撤回 | 并存时 fixed 保留且可使用，撤回后物理删除对应意向及受影响包，按项目 +1 |
| V03 | 客户端刷新候选、确认新版并替换挂载 | 使用现有两个 GET 与 PUT 完成显式更新，正确提交最新 revision，无隐式选版 |
| C01 | `withdraw_version` | 物理删除准确版本及整包意向，每项目 +1 |
| C02 | `publish_version(replaces)` 及新版并存 | 被替代 fixed 失效，并存 fixed 继续有效 |
| C03 | 单独删除个人文件 | 意向清理，无残留旧文件授权 |
| C04 | 隐私清理个人文件、会话及组合范围 | 清理意向、递增代次、失效旧键，异常全回滚 |
| C05 | 管理端下架及替换 | 委托服务一次完成，revision 与审计不重复 |
| C06 | 单独删除来源会话 | 物理清除 session 意向，目标历史安全遮蔽 |
| C07 | 0016 存量残留核查和修复 | 迁移不清业务行，修复可预览、可复核、有效意向保留 |

R01～R04 均额外断言 Turn、消息、引用、检索记录、快照及回执数量不增加，原装配摘要不改变。

**R06a～R06c 共同前置**

先完成一次成功 Turn 并验证原键能成功重放，再执行隐私清理。核对旧 `mutation_record` 保留且状态为 `invalidated`，目标会话已软删，工作区代次已递增。

旧工作区代次请求另断言 409 `WORKSPACE_STALE`。随后使用当前工作区代次分别执行 R06a～R06c。

三条断言都使用清理完成之后的数据库状态作为比较基准，核对零写入，并保留 `test_privacy_invalidation.py::test_f1_agent_run_key_bound_to_cleaned_conversation_is_409` 的既有回归。

### 8.2 通用与回归验收

| ID | 覆盖 |
|---|---|
| T01 | 会话创建矩阵、存量投影、列表过滤、深链 |
| T02 | 旧五入口、Agent 创建/确认/重放 409，跨项目 404 |
| T03 | 引用、反馈、Agent 项目参数、空值、重复值及旧键兼容 |
| T04 | 文件跨所有者、跨校、停校、适用条件、过期、OCR、构建及同 ID 重建 |
| T05 | pack 成员撤权、摘要错误、完整成员枚举及文件去重 |
| T06 | session 自引用、递归、pending、消息预算、稳定排序及同时间内容变化 |
| T07 | 「仅用所选」前端过滤，提交 `only_selected` 返回 422，空来源 422 `CONTEXT_REQUIRED`，超限、非法类型及服务端无隐式召回 |
| T08 | 装配后、调模型前、生成中、提交前分别发生撤权、项目变化及会话删除 |
| T09 | 同键并发最终仅一份成功业务结果，允许竞争方重放或暂时收到 `MUTATION_IN_PROGRESS`，不强制出现特定竞争错误。不同键同会话并发按提交顺序落库，消息 ID 有序、时间严格递增 |
| T10 | 仅验证通过的 `answered` 成功，拒答、澄清、取消、模型超时、503 配置错误、非法引用及 flush、finish、commit 故障注入均按 §5 比较全字段 |
| T11 | 管理反馈、点击、指标、知识缺口和评测候选全部排除 per_turn |
| T12 | 空库、0015→0016→0017、已有 0016、结构漂移、快照上限、不可变约束及降级阻断 |
| T13 | 一致备份、新路径恢复、身份、归属、原文件和外键完整性 |
| T14 | 工作区和项目切换、同项目不同会话、离线桌面、迟到响应、草稿及请求 ID 对账 |
| T15 | AST 与实际挂载双向清点，旧迁移文件摘要、17 个受保护测试文件及 333 个定义、7 个 INVARIANTS 摘要、21 个旧模型源码摘要及顺序、27 个新增模型白名单成员、完整迁移文件集合及恢复默认预期全部一致 |

**补充断言**

- `X-Idempotency-Key` 重复或与 `client_request_id` 不一致时返回 422 `VALIDATION_ERROR`。
- 仅正文首尾空白不同、来源排列不同或显式/省略默认 mode，规范化业务指纹相同。
- 正文内部空白、换行、Unicode 原始序列、来源版本或 mode 变化，规范化业务指纹不同。
- 引用映射中编号重复、编号未入模或编号与证据类型不符，输出验证失败且零写入。正文中多次引用同一证据仍复用一个编号。
- 来源会话并发修改时，按 §4.4 核对版本冲突与零写入。全量回归和 A2 一致性按 §9.3 验收。

---

## §9 关闭条件与验收命令 · 已确认（2026-12-30）

### 9.1 决策及遗留关闭证据

| 编号 | 关闭条件 | 必需证据 |
|---|---|---|
| O-012 / D-016 | A 方案及旧创建回执兼容统一 | A01～A04、T01，前后端类型及会话契约 |
| O-001 / D-002 | 引用详情和反馈完成项目授权 | S01～S06、T03、T11 |
| O-002 / D-002、D-007 | Agent 全路径实际归属复核，旧回执不破坏 | T02、T03、R06a～R06c、Agent 原子确认与 B06 旧键回归 |
| O-003 / D-006 | 新增撤权写入路径及存量残留修复完整 | C01～C07、R02、R04、R06a～R06c、R08、V01～V03、T08 |
| O-004 / D-003 | 明确不可逆边界，完成合成副本恢复验证 | T12、T13、T15，恢复记录及降级阻断证据 |
| O-015 / D-001、D-006、D-008 | 逐轮发送、快照、统一重放投影及失败无写入 | R01～R05、R06a～R06c、R07～R08、S01～S06、V01～V03、T04～T10、T14～T15 |
| D-004、D-005 | 单校、零挂载、历史归属及深链不回退 | T01、T04、T12 |
| D-009、D-012 | 合成或已授权验收，来源归属中文展示 | T14、验收环境和数据来源记录 |
| D-015 | 按 SHA 交接与独立评审 | 阶段记录、测试结果、未验项、签收对象 |

O-005、O-007 中直接影响逐轮版本选择和撤权竞争的部分纳入本轮验收。其余 P2 保留独立追踪。

### 9.2 开放顺序

```text
所有者确认契约（已于 2026-12-30 完成）
→ O-012
→ O-001、O-002、O-003、O-004
→ 0017 迁移和逐轮服务内部验证
→ O-015 联合验收
→ Foxtrot 独立复评
→ 所有者签收后开放
```

在开放条件满足前，保留当前项目会话创建、资料选择、草稿留存及旧入口 409 行为。

### 9.3 验收命令

以下命令用于实现后的运行验收。契约 PR 仅做文档与基线核对。`test_turns.py`、`test_turn_migration.py`、`test_project_revocation.py` 为新增测试的建议文件名。

**后端准入及既有边界**

```bash
cd backend
../.venv/bin/python -B -m pytest -q \
  tests/test_schema_admission.py \
  tests/test_route_inventory.py \
  tests/test_project_migration.py \
  tests/test_projects.py \
  tests/test_academics_timetable.py
```

**逐轮授权及跨接口回归**

```bash
cd backend
../.venv/bin/python -B -m pytest -q \
  tests/test_turns.py \
  tests/test_turn_migration.py \
  tests/test_project_revocation.py \
  tests/test_conversation_lifecycle.py \
  tests/test_citation_click.py \
  tests/test_citation_source_ref.py \
  tests/test_agent_confirm.py \
  tests/test_privacy_invalidation.py \
  tests/test_privacy_boundaries.py \
  tests/test_knowledge_package.py \
  tests/test_database_lifecycle.py
```

**全量后端以及既有报告一致性**

```bash
cd backend
../.venv/bin/python -B -m pytest -q
../.venv/bin/python -B -m app.evaluation_a2 --check
```

**前端，使用 Node 24 和已安装锁定依赖**

```bash
cd frontend
TZ=UTC npm test -- \
  src/api/__tests__/projects.test.ts \
  src/stores/__tests__/projects.test.ts \
  src/views/AssistantPage.test.ts \
  src/views/AssistantPage.desktop.test.ts \
  src/components/SourceDrawer.test.ts \
  src/components/AgentPreview.test.ts

TZ=UTC npm test
npm run typecheck
npm run build
```

各命令组从仓库根目录开始。A2 仅执行 `--check` 一致性检查，禁止覆盖报告、修改冻结题或依据冻结题调参。

容器恢复及 PG 实库验证待获得相应环境授权后独立执行。容器 `backup.sh --verify-restore` 必须满足其原有停写、环境和恢复目标前置条件。

验收归档应包含准确 SHA、环境、测试 ID、结果、恢复记录、结构指纹、实际路由清点和未验项。不得以静态清点代替运行验收。
