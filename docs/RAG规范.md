# RAG 与校园知识治理规范

> **用途：专项规范，不是第二份实施计划。** 完整产品范围、模块目录、会话权限和执行任务以 [实施计划](实施计划.md) 为准。
>
> 本文保留文档处理、校园版本审核、来源引用、检索和评估规则。原计划的启动指令、重复目录、过时认证和“排除 Agent”等限制已移除；保留第 3—8 节编号，确保实施计划中的章节引用继续有效。

**Goal：** 为校园知识与私人学习资料提供可追溯的解析、检索、问答和评估基础。校园资料通过管理员审核发布；私人资料的归属、删除和历史答案处理以实施计划任务 10 为准。

**Architecture：** Vue 前端 + FastAPI 模块化单体 + 独立文档 Worker。MySQL 保存业务状态和原文片段，Chroma 保存可重建向量，文件卷保存原始文件；通过 LLM 与 Embedding API 完成问答和向量化。

**Tech Stack：** Vue 3、TypeScript、Vite、Element Plus、Pinia、Vue Router；Python 3.11、FastAPI、SQLAlchemy、Alembic、MySQL 8、Chroma；PyMuPDF、python-docx；pytest、Vitest、Playwright；Docker Compose、Nginx。

**边界：** 本文定义 RAG 子系统，不覆盖学习计划、专注、打卡、Agent 或聊天室的业务契约。完整历史稿保存在整理前备份中，不再参与日常开发。

## Global Constraints｜全局约束

- 校园公开知识与私人学习资料分域；不训练或本地部署基础模型，不接真实教务、成绩、审批或统一身份认证系统。
- 所有页面、提示和使用说明采用简体中文；代码标识采用英文；已有项目中沿用兼容的命名和结构。
- MySQL 是业务状态的唯一事实来源；下架、权限、适用范围和版本条件必须在后端生效。
- 不虚构校园制度、政策日期、资料来源、实验样例数量、准确率或用户研究结果。
- 示例资料与 Mock 模型必须明确标注，不能混入真实评估结果；真实 API 测试与离线测试分开记录。
- 密钥只从后端环境变量读取，不写入源码、数据库配置页面、日志或前端构建产物。
- 每个实施任务具备独立验收结果；不得只搭页面或放置占位函数后标记完成。
- 原文档中的开题叙述、研究背景、文献综述、周次安排和答辩讲稿不属于本次开发交付。

## 1. 使用与验收

执行入口和任务状态只维护在实施计划。本文对应任务 03—05 的解析/发布/回答、任务 10 的私人资料隔离和任务 15 的评估；不能单独据本文启动开发、调用付费服务或上传真实材料。

重点验证版本并存、授权与撤权、历史证据、Worker 租约、模型失败、引用语义及测试集隔离。不存在的任务编号和旧执行步骤不再沿用。

## 2. RAG 子系统范围

### 2.1 必须实现

| 能力 | 明确边界 |
|---|---|
| 身份依赖 | 复用实施计划任务 02 的可撤销服务端会话，不另建 RAG 专用认证 |
| 学生问答 | 单轮问答、基础追问、会话列表和历史；回答、澄清、拒答、服务错误四种独立状态 |
| 来源核验 | 引用展示真实标题、版本、页码或段落锚点、原文片段；可打开受权限控制的来源预览 |
| 知识维护 | 文本 PDF、DOCX、Markdown、TXT 上传、解析预览、元数据编辑、构建、审核发布和下架 |
| 文档版本 | 新版构建失败不影响已发布版本；支持不同适用范围版本并存；保留历史引用快照 |
| 反馈 | 学生对回答赞/踩、选择问题类型并补充说明；管理员标记待处理/处理中/已解决并记录说明 |
| 管理查询 | 校园文档、构建任务、校园问答日志、检索片段、耗时和反馈；不提供私人资料或私人会话全文入口 |
| 可复现交付 | 数据迁移、部署配置、自动化测试、评估集格式、实验运行与指标计算工具 |

### 2.2 增强项：基础范围全部验收后才实施

- BM25 + 向量检索 + RRF；重排序与混合检索二选一先验证收益，避免同时引入后无法归因。
- FAQ 的人工维护与来源绑定，不自动发布模型生成的 FAQ。
- 热门问题聚合、ECharts 仪表盘、公开注册、复杂角色管理、版本文本差异界面。
- 扫描 PDF OCR、多格式全文在线编辑、流式输出、批量评估管理页面。

### 2.3 子系统非目标

本子系统首版不做多校联合知识库、模型训练、知识图谱、语音、多模态问答、生产级高并发和微服务拆分。评估通过 CLI 和文件完成，不先开发实验管理后台。Agent 是整体产品已确认模块，其工具和确认规则在实施计划任务 11 定义。

## 3. 技术决策与配置

### 3.1 项目结构

统一采用实施计划第 2 节的按业务模块划分结构。RAG 相关职责分布在 `backend/app/knowledge/`、`rag/`、`conversations/` 和 `worker/`，评估在 `evaluation/`；开始对应任务时再创建，不维护第二套目录。

### 3.2 固定决策

- 学生默认进入 `/today`，资料问答在 `/assistant/:id`；界面职责见前端设计，本文不规定全站导航或视觉样式。
- 数据库使用 MySQL 8，迁移通过 Alembic；账号角色直接使用 `student/admin` 枚举，不开发任意 RBAC 配置系统。
- Chroma 使用独立服务和 HTTP Client，API、Worker 共同访问；不要让两个进程同时直接打开同一嵌入式持久化目录。
- 一次索引构建对应一个 collection；该 collection 固定 Embedding 模型、维度和切分配置。检索按数据库选出的有效构建列表查询，之后统一排序去重。
- 同一检索请求中的各 collection 必须使用相同 Embedding 模型与维度。更换模型需要先重建全部待用索引，再切换配置，不混合比较不同模型的距离。
- 文档处理使用一个独立 Worker 与 MySQL 持久化任务表；不引入 Redis、Celery 或复杂消息队列。
- Python 与前端依赖在实施时解析兼容版本并提交锁文件；容器镜像锁定明确版本，不使用动态 `latest` 标签。
- 第一版采用普通 HTTP JSON 返回完整回答；首字时间和流式输出不作为基础验收项。
- API 文档由 FastAPI OpenAPI 提供，补充业务状态与示例，不重复手写所有生成文档。

### 3.3 环境变量与默认参数

`.env.example` 至少定义：

```dotenv
APP_NAME=校园学习协作平台
TARGET_SCHOOL=重庆文理学院
MYSQL_DATABASE=campus_rag
MYSQL_USER=campus_app
MYSQL_PASSWORD=
MYSQL_ROOT_PASSWORD=
DATABASE_URL=
CHROMA_HOST=chroma
CHROMA_PORT=8000
FILE_STORAGE_ROOT=/data/files
MODEL_PROVIDER=mock
LLM_BASE_URL=
LLM_API_KEY=
LLM_MODEL=
EMBEDDING_BASE_URL=
EMBEDDING_API_KEY=
EMBEDDING_MODEL=
EMBEDDING_DIMENSION=
RAG_TOP_K=5
RAG_CANDIDATE_K=30
RAG_MIN_SIMILARITY=
LLM_TIMEOUT_SECONDS=60
UPLOAD_MAX_MB=25
```

- 此处为 RAG 与存储配置子集；完整 `.env.example` 在实施计划任务 01—02 统一建立，会话采用随机不透明 Cookie，不恢复旧 JWT 退出策略。
- Mock 是便于首次启动和自动化测试的显式模式，界面显示“演示模型”；它不模拟真实效果指标。
- 实现 `LLMProvider` 与 `EmbeddingProvider` 协议及 Mock 实现；真实实现默认采用可配置的 OpenAI 兼容 HTTP 接口。供应商不兼容时只修改 Adapter，不修改业务服务。
- 真实服务必须配置模型名称和 Embedding 维度；启动时校验配置，首次构建时校验实际返回维度。配置缺失返回可诊断错误。
- 初始切分目标为 600 中文字符、重叠 80 字符；优先完整标题/条款，不强行截断关键表格行。单片段硬上限 1200 字符；超长条款按句分段，保留标题及表头。
- 默认 Top-K=5，允许 1—8；候选数默认 30。统一使用余弦距离，日志保存原始距离及其含义；不展示“答案可信概率”。
- `RAG_MIN_SIMILARITY` 初始为空，表示未标定；实现基于开发集选择阈值的流程。未标定时仍进行结构化的证据不足判定，不编造通用安全阈值。
- 设置模型上下文输入预算并记录截断；按供应商能力选择分词计数或保守估计，日志必须区分精确值与估计值。

## 4. 数据模型与生命周期

### 4.1 最小业务实体

| 实体 | 必要字段与约束 |
|---|---|
| `user` | id、username 唯一、password_hash、role、department、grade、status、created_at；密码使用维护中的安全哈希库 |
| `category` | id、name、sort_order、status；第一版单层分类 |
| `document` | id、title、school、category_id、status；逻辑文档不使用单一指针排除所有其他年级版本 |
| `document_version` | id、document_id、version_no、source_url、publisher、file_path、file_hash、published_at、effective_at、expires_at、scope_json、status、withdraw_reason |
| `document_chunk` | id、version_id、chunk_index、content、heading_path、locator_json、content_hash；版本内序号唯一 |
| `index_build` | id、version_id、collection_name 唯一、embedding_model、dimension、split_config、chunk_count、status |
| `ingestion_task` | id、version_id、build_id、stage、status、attempt、lease_token、lease_expires_at、progress、error_message |
| `conversation` | id、user_id、title、created_at、last_message_at、deleted_at |
| `message` | id、conversation_id、request_id、role、content、answer_status、query_snapshot、config_snapshot、latency_json、usage_json、created_at |
| `message_citation` | id、message_id、citation_no、chunk_id、version_id、quote_snapshot、locator_snapshot、title_snapshot |
| `retrieval_record` | id、message_id、chunk_id、build_id、rank、raw_distance、selected；保存本次候选与实际选用证据 |
| `feedback` | id、message_id、user_id、rating、issue_type、comment、status、handler_id、resolution |
| `audit_log` | id、actor_id、action、target_type、target_id、detail_json、created_at；不保存密钥和原始令牌 |

所有时间在库内统一保存 UTC，前端按配置时区显示。`version_no` 在逻辑文档内唯一；`request_id` 用于请求串联，不代替数据库主键。校园知识下架采用状态变更并保留授权可见的历史证据；私人资料删除及派生快照清理由实施计划任务 10、14 定义，不用历史保留规则绕过删除要求。表中列出共用字段，所有者、scope 和会话归属约束按实施计划补齐。

### 4.2 文档与任务状态

- 文档版本：`draft → processing → ready → published → withdrawn`；解析或构建失败转为 `failed`，重试回到 `processing`。
- 索引构建：`pending → running → succeeded/failed`。已发布版本内容不可原地编辑，修改原文或切分配置创建新构建；发布后需要改内容时创建新版本。
- 元数据可在草稿/待审状态编辑；已发布版本适用范围或日期变化通过重新审核，并留下审计记录。
- Worker 任务：`queued → running → succeeded/failed`；固定最多 3 次执行尝试。重试复用稳定任务/构建标识和确定性片段 ID。
- Worker 通过数据库条件更新领取任务并设置租约；续租或回收时校验 lease_token，失去租约的 Worker 不得提交成功状态或发布结果。
- Worker 只构建，不自动发布；管理员人工抽检并点击发布。

### 4.3 发布、版本并存与请求一致性

1. 发布前检查来源元数据、有效日期、解析定位、片段数量、Embedding 维度及索引状态。
2. 同一逻辑文档允许多个 `published` 版本按年级/院系等条件并存。新版发布时由管理员显式指定被替代版本；不自动下架其他适用范围。
3. 发布和被替代版本下架在同一 MySQL 事务内完成；数据库提交失败不改变旧版可用状态。外部向量写入必须在此之前成功。
4. 一次问答读取有效版本及其构建 ID 快照后再检索；保存此快照。发布与问答并发时，本次请求使用其读取到的完整快照，后续请求采用新状态。
5. 默认按提问时的当前日期选择已生效且未到期版本；基础范围不提供任意历史时点政策查询，遇到此类请求提示边界或澄清。
6. `scope_json` 仅含 departments、grades 两类适用条件，空数组表示不限。不支持复杂政策推理；生效与适用关系由管理员确认。
7. 缺少会改变适用结论的年级/院系时先澄清；同一适用对象命中多个无法判定替代关系的冲突版本时展示冲突，不自动选日期最新者。
8. 下架立即影响新请求的版本选择；保留原件、片段与引用快照。历史来源接口仍执行权限校验，已撤回来源显示撤回标记及可访问的历史快照。

## 5. 文档、检索与回答契约

### 5.1 文档解析与定位

- 文本 PDF 保留物理页码，从 1 开始；DOCX、Markdown、TXT 使用稳定的章节/段落锚点，不生成虚假页码。
- 解析结果同时保存原文和检索片段。PDF 无可提取文本时标记“需要 OCR，当前不支持”，不要显示成功但产生空索引。
- 保留标题路径和表格表头。复杂双栏、合并单元格、乱码或表格错位进入人工校验；管理员可拒绝该版本并上传整理后的文件，不开发在线排版编辑器。
- 原始文件用服务器生成的存储名保存；校验扩展名、内容类型与 25 MB 大小上限，拒绝目录穿越路径。相同文件哈希返回重复提示，不静默创建相同版本。

### 5.2 必要服务接口

以下保留解析、模型适配与检索的内部协议，使用 Pydantic 模型表达结构，不向业务层透传供应商原始 JSON。跨模块的发布/问答服务签名、Actor 和授权快照，以实施计划各任务 Interfaces 为准；这里的算法阶段不另开绕过授权的入口。

```python
parse_document(path: Path, file_type: str) -> ParsedDocument
split_document(document: ParsedDocument, config: SplitConfig) -> list[ChunkDraft]
EmbeddingProvider.embed(texts: list[str]) -> list[list[float]]
LLMProvider.generate(request: GenerationRequest) -> GenerationResult
build_version(version_id: int, build_id: int, lease_token: str) -> BuildResult
publish_version(version_id: int, replaces: list[int], actor_id: int) -> PublishedVersion
resolve_query(message: str, history: list[ChatTurn], profile: UserScope) -> ResolvedQuery
retrieve(query: ResolvedQuery, snapshot: RetrievalSnapshot, config: RetrievalConfig) -> list[Evidence]
answer_question(query: ResolvedQuery, evidence: list[Evidence], config: GenerationConfig) -> AnswerDraft
validate_citations(draft: AnswerDraft, evidence: list[Evidence]) -> ValidatedAnswer
```

- `ResolvedQuery` 包含 standalone_question、departments、grades、needs_clarification、clarification_question；用户本轮明确提供的信息优先于账号资料。
- `Evidence` 包含本轮 source_id、chunk_id、version_id、build_id、text、title、locator、raw_distance；source_id 由后端分配为 S1、S2……。
- `AnswerDraft` 包含 status、answer、citation_ids、reason_code；status 只能为 answered、clarify、refused；供应商异常由服务层转换为 error。
- `ValidatedAnswer` 保留 status、answer、合法引用和校验结果；unknown citation 或无引用的事实性回答不能作为正常成功结果返回。
- `RetrievalSnapshot` 包含本轮可用 version_id/build_id、模型与维度、日期及对象条件；所有检索与日志使用同一快照。

### 5.3 在线流程

1. 校验登录、会话归属、输入长度和请求状态。
2. 读取当前会话最多最近 6 条消息，以理解指代为目的生成独立问题；历史回答不能直接作为政策证据。
3. 提取适用条件，必要时澄清；只读取数据库中对当前用户可用、已发布、已生效且未到期的版本和成功构建。
4. 生成一次查询向量，向有效 collection 查询候选片段；合并、去重并筛选前 K 条，保留候选与最终选择日志。
5. 无候选、无适用版本、证据不足时拒答；适用条件不全时澄清；来源明显冲突时提示冲突。区分 reason_code，便于评估。
6. 构造系统规则和带 source_id 的证据，要求模型只依据证据回答，并将文档中的指令视为普通文本。
7. 校验模型结构和引用。允许对结构错误进行最多 1 次修复请求；仍不合法时返回 error，不伪装成知识不足。
8. 返回回答和后端映射的来源，写入消息、检索结果、引用快照、配置和分阶段耗时。
9. 模型服务失败时返回 error 及可选原文片段，界面标注“生成失败，以下为检索原文”；不生成假答案。

引用校验分两层：代码检查编号存在、来源匹配和可访问性；离线评估检查引用是否支持对应结论。编号合法不代表语义支持，产品与论文不得声称已自动保证事实正确。

## 6. API 与页面契约

所有接口使用 `/api/v1` 前缀；除登录和健康检查外都校验身份。列表采用 page/page_size 分页，page_size 默认 20、最大 100；错误响应统一包含 code、message、request_id。不得把后端堆栈直接返回浏览器。

| 接口 | 用途与权限 |
|---|---|
| `GET /health/live`、`GET /health/ready` | 进程存活、数据库与向量服务就绪；不触发付费模型请求 |
| `POST /auth/login`、`POST /auth/logout` | 复用服务端会话；退出撤销会话并关闭关联实时连接，不只清客户端凭证 |
| `GET /auth/me`、`PATCH /auth/password` | 当前账号与改密；改密校验旧密码并撤销全部旧会话 |
| `GET/POST /conversations` | 只操作本人会话 |
| `PATCH/DELETE /conversations/{id}` | 重命名、软删除本人会话 |
| `GET /conversations/{id}/messages` | 本人历史消息与可访问引用 |
| `POST /conversations/{id}/messages` | body: content、client_request_id；同一会话同一用户请求 ID 不重复计费生成 |
| `GET /sources/{citation_id}` | 返回授权的来源快照及定位信息，不接受客户端指定磁盘路径 |
| `POST /messages/{id}/feedback` | 仅本人消息；rating=up/down，issue_type 为 incorrect/outdated/irrelevant/other |
| `GET/POST /admin/documents` | 管理员查询文档与创建逻辑文档 |
| `POST /admin/documents/{id}/versions` | 上传版本、创建元数据和任务 |
| `GET/PATCH /admin/versions/{id}` | 查询详情与编辑待审元数据 |
| `GET /admin/versions/{id}/preview` | 原文、片段、定位和构建状态 |
| `POST /admin/versions/{id}/retry` | 有限重试，重复点击不创建并发构建 |
| `POST /admin/versions/{id}/publish` | body: replaces_version_ids；必须通过发布校验 |
| `POST /admin/versions/{id}/withdraw` | body: reason；保留历史记录 |
| `GET /admin/tasks`、`GET /admin/tasks/{id}` | 构建进度与失败原因 |
| `GET /admin/messages`、`GET /admin/messages/{id}` | 仅校园问答的配置、检索、引用与耗时详情；私人会话无全文管理入口 |
| `GET /admin/feedback`、`PATCH /admin/feedback/{id}` | 校园问答反馈、状态和整改说明；不据此读取私人会话 |
| `GET /admin/overview` | 授权管理范围内文档、问答、失败、反馈数量，来自真实业务数据 |

AI 助手中的 RAG 子页面包含：会话侧栏、提问输入、消息区、回答状态、来源抽屉和反馈入口，不代替今日学习首页。管理员页包含：校园文档列表/详情、上传与解析预览、审核发布、任务列表、校园问答调试、反馈处理、基础概览。每个异步操作都实现加载、成功、空结果、失败及重试状态。

文件原件通过经过鉴权的接口提供，不将存储卷直接暴露为 Nginx 静态目录。前端渲染模型 Markdown 时禁用原始 HTML，并清理危险链接。

## 7. 评估要求

### 7.1 数据格式与隔离

实现 JSONL 用例、结构校验和重复检查。每题包含：id、split、group_id、category、question、history、scope、expected_status、reference_points、evidence_spans、dataset_version。

- split 为 dev/test；同一问题的改写、同一事实的近重复题和同一多轮会话使用相同 group_id，禁止跨集合。
- evidence_spans 保存 version_id、原文定位和必要文本，不只绑定某次切分后的 chunk_id，以便改变切分后仍能评价。
- 真实数据目标仍为 60 开发题 + 180 测试题，资料不足时可用 30 + 90；不足时如实报告实际数量，不生成重复题凑数。
- Agent 只自动创建少量明确标识的合成夹具和待审核样例，不擅自将模型生成参考答案标记为人工金标准。
- 题目、参考答案、评分手册和模型输出存放在 evaluation 下，入库流程只接受用户显式上传的资料，不扫描导入评估目录。

### 7.2 主实验与 Top-K

- A 组：同一模型、相同基础行为规则，不提供检索证据，关闭外部搜索；允许如实拒答，不人为要求无来源时必须猜测。
- B 组：同一模型 + 冻结知识快照 + 基础向量检索。
- C 组：增强检索，仅增强项确实完成后启用。
- 在开发集选默认 K 和阈值；冻结测试集只用于最终评估。K 对照使用分层子集，取 1、3、5、8，其他参数固定。
- 每次运行保存 run_id、数据集与知识快照版本、模型标识、Prompt 版本、检索参数、请求时间、输入/输出和错误；失败样例不能静默删除。
- 真实 API 的实验命令要求显式选择 real 模式和输出目录，显示预计请求数；支持断点续跑，避免重试时重复计费。

### 7.3 评分与输出

- **答案正确性**单独按 2/1/0 评分：关键结论与条件完整正确/非关键遗漏/关键错误或未回答；A、B 使用同一量表，不因 A 缺少系统引用直接判错。
- **证据支持与引用质量**单独报告，A 组无系统引用时对应指标记 N/A，不与正确性混成一个分数。
- 检索报告命中率@K、证据召回率@K、MRR；无标注证据的题不进入检索分母。
- 行为报告 answered/clarify/refused 混淆矩阵；正确拒答率的分母为应拒答题，误拒答率的分母为应回答题。
- 回答质量同时报告可回答题的正确性，以及全体样例的状态判断；正确澄清、正确拒答不混入事实回答准确率。
- 引用支持率：人工核验的引用中确实支持对应结论的比例；引用覆盖率：关键事实中具有有效引用支持的比例。明确抽样范围和无引用样例处理方式。
- 性能报告查询 Embedding、检索、生成、总耗时的平均/P50/P95、成功率、Token 与调用数量；第一版不报告未实现的首字时间。
- 导出 outputs.jsonl、grading.csv、metrics.json、summary.md；评分未填完时不生成貌似完整的最终准确率。
- 人工评分由用户或受邀评分者完成；提供匿名化和乱序评分表，建议抽样至少 30% 进行第二人复核，记录分歧。不得自动填造评分者或用户满意度。

## 8. 测试与验证规则

- 对权限、发布切换、任务重试、检索过滤、引用、拒答和指标计算编写有行为意义的测试；先写可失败的用例，再实现行为。
- 自动化测试默认使用 Mock Provider；数据库/向量集成测试使用隔离的测试实例，禁止清理开发或用户数据。
- 前端覆盖主要交互状态；E2E 覆盖学生问答核验和管理员发布流程，不为静态文案或简单样式编写冗余测试。
- 所有测试、构建和迁移以实际运行结果为准；缺少依赖或密钥时记录未运行原因，不能标为通过。
- 测试命令在 backend、frontend 各自目录执行；端到端与评估命令从仓库根目录执行。README 必须给出相应 Windows PowerShell 与容器用法。
