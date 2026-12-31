export interface User {
  id: number;
  username: string;
  role: "student" | "admin";
  display_name: string;
  department: string;
  grade: string;
  major?: string;
  graduation_year?: number | null;
  school_id?: number;
  school_name?: string;
}

export interface WorkspaceProfile {
  display_name: string;
  department: string;
  grade: string;
  major: string;
  graduation_year: number | null;
  school_id: number;
  school_name: string;
}

export interface WorkspaceCapabilities {
  study: boolean;
  govern: boolean;
  sync: boolean;
  demo_reset: boolean;
  desktop_gateway: boolean;
}

export interface WorkspaceGenerationModel {
  provider: string;
  model: string;
}

export interface WorkspaceEmbeddingModel {
  provider: string;
  model: string;
  dimension: number;
}

/** POST /api/v1/system/session 票据兑换响应。 */
export interface SystemSessionResponse {
  workspace_id: string;
  generation: number;
  csrf_token?: string;
  expires_at: string;
  session_token?: string;
}

/** GET /api/v1/system/bootstrap 工作区启动引导响应。 */
export interface SystemBootstrapResponse {
  auth_mode: "local";
  workspace_id: string;
  generation: number;
  owner_id: number;
  is_demo: boolean;
  profile: WorkspaceProfile;
  capabilities: WorkspaceCapabilities;
  generation_model: WorkspaceGenerationModel;
  embedding_model: WorkspaceEmbeddingModel;
  csrf_token?: string;
  expires_at: string;
}

/** POST /api/v1/system/demo/reset 示例库重置响应。 */
export interface DemoResetResponse {
  ok: boolean;
  workspace_id: string;
  generation: number;
  is_demo: boolean;
  replayed: boolean;
}

export interface Task {
  id: number;
  plan_id: number | null;
  plan_title: string | null;
  title: string;
  scheduled_date: string;
  /** B05-01：计划开始时刻（HH:MM:SS），未设置时为 null。 */
  planned_start_time: string | null;
  estimated_minutes: number;
  priority: "low" | "normal" | "high";
  status: "todo" | "done" | "archived";
  version: number;
  completed_at: string | null;
  is_overdue: boolean;
  /** M3-C：任务类型（普通任务 / 截止日期 DDL）。 */
  kind?: "task" | "deadline";
  /** M3-C：DDL 截止时间戳（ISO UTC），普通任务通常为 null。 */
  due_at?: string | null;
}

export interface Plan {
  id: number;
  title: string;
  goal: string;
  start_date: string;
  end_date: string;
  daily_minutes: number;
  status: string;
  version: number;
  task_total: number;
  task_done: number;
}

export interface FocusSession {
  id: number;
  status: "running" | "paused" | "completed" | "cancelled";
  target_minutes: number;
  accumulated_seconds: number;
  remaining_seconds: number;
  progress: number;
  server_now: string;
  started_at: string;
  ended_at: string | null;
  version: number;
  task: { id: number; title: string } | null;
  /** M3-C：服务端真实 client_uuid，用于跨网离线续接。 */
  client_uuid?: string | null;
  /** M3-C：活跃段起点时间戳（ISO UTC）。 */
  last_resumed_at?: string | null;
  /** 仅在后端本次请求触发失联截断结算时出现。 */
  stale_truncated?: boolean;
  /** 失联结算窗口的分钟数；仅与 stale_truncated 同时出现。 */
  stale_minutes?: number;
}

export interface Checkin {
  id: number;
  local_date: string;
  note: string;
  share_note: boolean;
  created_at: string;
}

export interface DaySummary {
  date: string;
  focus_seconds: number;
  tasks_done: number;
  checked_in: boolean;
}

export interface Summary {
  start: string;
  end: string;
  days: DaySummary[];
  totals: {
    focus_seconds: number;
    tasks_done: number;
    full_pomodoros: number;
    checkin_days: number;
    todo_tasks: number;
    active_plans: number;
    /** 仅在请求区间超过 366 天被截断时出现。 */
    range_truncated?: boolean;
    requested_start?: string;
    requested_end?: string;
  };
  streak: number;
}

export interface TodayResponse {
  date: string;
  weekday: string;
  tasks: Task[];
  unplanned: Task[];
  /** M3-C：近 7 天（含逾期 7 天内）未完成 DDL 列表。 */
  deadlines?: Task[];
  plans: Plan[];
  focus: FocusSession | null;
  checkin: Checkin | null;
  summary: Summary;
  /** 本次 /today 读取触发了失联结算；focus 已结束并按既有契约置 null。 */
  stale_truncated?: boolean;
}

/** 文档引用：沿用原数字 ID 与原字段；逐轮新引用附 `kind:"document"`，旧引用缺 kind 时按文档解释。 */
export interface DocumentCitation {
  citation_id: number;
  citation_no: number;
  title: string;
  publisher: string;
  version_no: number;
  locator_text: string;
  scope: string;
  published_at?: string | null;
  effective_at?: string | null;
  state?: string;
  reason?: string | null;
  accessible?: boolean;
  usable?: boolean;
  source_ref?: SourceRef;
  kind?: "document";
}

/** 会话引用（F02-03 §3.6）：ID 为 `s-{turn_id}-{citation_no}` 字符串，标题固定「会话资料」，定位固定「会话消息」。 */
export interface SessionCitation {
  kind: "session";
  citation_id: string;
  citation_no: number;
  scope: "project";
  title: string;
  source_conversation_id: number;
  source_message_id: number;
  role: "user" | "assistant";
  locator_text: string;
  accessible: boolean;
}

export type Citation = DocumentCitation | SessionCitation;

export function isSessionCitation(citation: Citation | null | undefined): citation is SessionCitation {
  return Boolean(citation && citation.kind === "session");
}

export interface Message {
  id: number;
  role: "user" | "assistant";
  request_id?: string | null;
  content: string;
  answer_status: "answered" | "clarify" | "refused" | "error" | "cancelled" | null;
  reason_code: string;
  created_at: string;
  citations: Citation[];
  feedback: { rating: string; issue_type: string; status: string } | null;
  /** F02-03 §4.3：逐轮回答按当前可见性整体掩码（正文与引用均不展示）。 */
  masked?: boolean;
  mask_reason?: string;
}

interface ConversationBase {
  id: number;
  title: string;
  created_at: string;
  last_message_at: string;
  message_count: number | null;
}

/** 旧会话：scope 保持 campus/personal/study 三值，使用旧发送入口。 */
export interface LegacyConversation extends ConversationBase {
  scope: "campus" | "personal" | "study";
  /** 0016 之前的旧后端可能不带；缺省按 legacy 解释。 */
  context_mode?: "legacy" | null;
  /** 旧会话由后端归入默认项目。 */
  project_id?: number | null;
}

/** 逐轮会话（F02-03 §1.3 A 方案）：per_turn 一律对外投影 scope="project"，并带项目归属。 */
export interface ProjectConversation extends ConversationBase {
  scope: "project";
  context_mode: "per_turn";
  project_id: number;
}

export type Conversation = LegacyConversation | ProjectConversation;

export function isProjectConversation(
  conversation: Conversation | null | undefined,
): conversation is ProjectConversation {
  return Boolean(conversation && conversation.context_mode === "per_turn");
}

/* ---------- F02-03 逐轮（Turn）请求、响应与公开上下文 ---------- */

export interface Turn {
  id: number;
  conversation_id: number;
  project_id: number;
  client_request_id: string;
  /** 首次提交时的项目版本；重放不随项目前进而改变。 */
  project_revision: number;
  created_at: string;
}

export interface TurnContextSource {
  kind: "file" | "pack" | "session";
  source_id: string;
  version: string;
  mode: "default" | "fixed";
  /** 该来源是否确有内容进入模型输入。 */
  used: boolean;
}

/** 公开上下文：只含来源身份与是否入模，不含来源正文、快照或检索片段。整体掩码时为 null。 */
export interface TurnPublicContext {
  sources: TurnContextSource[];
}

export interface TurnResponse {
  turn: Turn;
  user: Message;
  assistant: Message;
  context: TurnPublicContext | null;
  replayed: boolean;
}

export interface PdfLocator {
  page?: number | null;
  bbox?: [number, number, number, number] | null;
  page_width?: number | null;
  page_height?: number | null;
  heading?: string | null;
}

/** 文档来源详情（现有 `GET /sources/{citation_id}` 形状）。 */
export interface DocumentSourceDetail {
  kind?: "document";
  citation_id: number;
  citation_no: number;
  title: string;
  publisher: string;
  version_no: number;
  scope: string;
  locator: Record<string, unknown>;
  locator_text: string;
  quote: string;
  accessible: boolean;
  state: "available" | "withdrawn" | "deleted" | "not_effective";
  withdrawn_reason: string;
  departments: string[];
  grades: string[];
  is_demo: boolean;
  source_ref?: SourceRef;
  /** M3-D：可访问时透出的文档与版本标识，不可访问时为 null。 */
  document_id?: number | null;
  version_id?: number | null;
}

/** 会话引用详情可读（F02-03 §3.6）：只含安全摘录与定位，不含来源会话标题。 */
export interface SessionSourceDetail {
  kind: "session";
  citation_id: string;
  citation_no: number;
  scope: "project";
  title: string;
  source_conversation_id: number;
  source_message_id: number;
  role: "user" | "assistant";
  quote: string;
  locator_text: string;
  accessible: true;
  masked: false;
}

/** 会话引用安全掩码：目标可见且引用身份合法，但来源已不可展示。 */
export interface MaskedSessionSourceDetail {
  kind: "session";
  citation_id: string;
  citation_no?: number;
  accessible: false;
  masked: true;
  reason: string;
  quote: "";
}

export type SessionSourceDetailResult = SessionSourceDetail | MaskedSessionSourceDetail;

export type SourceDetail = DocumentSourceDetail | SessionSourceDetailResult;

export function isSessionSourceDetail(
  detail: SourceDetail | null | undefined,
): detail is SessionSourceDetailResult {
  return Boolean(detail && detail.kind === "session");
}

export interface AgentAction {
  id: number;
  run_id: number | null;
  action_type: "plan.create" | "task.reschedule";
  status: "pending" | "succeeded" | "failed" | "cancelled" | "expired";
  summary: string;
  preview_hash: string;
  expires_at: string;
  preview: {
    plan?: {
      title: string;
      goal: string;
      start_date: string;
      end_date: string;
      daily_minutes: number;
      tasks: { title: string; scheduled_date: string; estimated_minutes: number; priority: string }[];
    };
    task_id?: number;
    title?: string;
    from_date?: string;
    to_date?: string;
    affected_dates?: string[];
    task_count?: number;
    /** M3-D：60 条任务上限截断时标注实际覆盖日期区间与来源绑定。 */
    covered_start?: string;
    covered_end?: string;
    truncated?: boolean;
    source_binding?: {
      wiki_id?: number;
      wiki_version?: number;
      sources?: Array<{
        document_id: number;
        version_id: number;
        file_hash: string;
        parser_version?: string;
      }>;
    };
  };
  result: { href?: string; plan_id?: number; task_id?: number };
}

export interface AgentClarifyCandidate {
  id: number;
  title: string;
  scheduled_date: string;
}

export interface AgentClarify {
  candidates: AgentClarifyCandidate[];
  reason: string;
}

export interface AgentRunResult {
  run: {
    /** 澄清路径零写入，不落 AgentRun，因此 id 为 null。 */
    id: number | null;
    intent: string;
    status: string;
    reply: string;
    tools: string[];
    rounds: number;
  };
  action: AgentAction | null;
  clarify?: AgentClarify | null;
}

export interface DocumentVersion {
  id: number;
  document_id: number;
  document_title?: string | null;
  updated_at?: string;
  version_no: number;
  status: "draft" | "processing" | "ready" | "published" | "failed" | "withdrawn" | "deleted";
  publisher: string;
  source_url: string;
  file_name: string;
  file_type: string;
  published_at: string | null;
  effective_at: string | null;
  expires_at: string | null;
  departments: string[];
  grades: string[];
  chunk_count: number;
  embedding_dimension: number;
  build_state: string;
  needs_ocr: boolean;
  error_message: string;
  withdraw_reason: string;
  is_demo: boolean;
  created_at: string;
  /** M3-D：解析器版本与 PDF 真实页数预检字段（fail-closed）。 */
  parser_version?: string;
  has_pdf_file?: boolean;
  pdf_page_count?: number | null;
  pdf_preview_allowed?: boolean;
}

export interface LibraryDocument {
  id: number;
  title: string;
  category: string;
  scope: string;
  status: string;
  is_demo: boolean;
  created_at: string;
  version_count: number;
  published_count: number;
  latest_version: DocumentVersion | null;
  versions: DocumentVersion[];
  available_scopes: { version_no: number; departments: string[]; grades: string[] }[];
}

export interface ReaderParagraph {
  id: number;
  text: string;
  page: number | null;
  locator_text: string;
  cited: number;
  hit: boolean;
  section_id?: number | null;
  locator?: PdfLocator | null;
  bbox?: [number, number, number, number] | null;
}

export interface ReaderSection {
  id: string;
  heading: string;
  paragraphs: ReaderParagraph[];
}

export interface ReaderVersionSummary {
  id: number;
  version_no: number;
  status: string;
  effective_at: string | null;
  departments: string[];
  grades: string[];
  chunk_count: number;
}

export interface ReaderDocument {
  id: number;
  title: string;
  category: string;
  scope: string;
  is_demo: boolean;
  applies: boolean;
  applies_reason: string;
  version: DocumentVersion;
  versions: ReaderVersionSummary[];
  previous_version_no: number | null;
  version_changes: { field: string; old: string; new: string }[];
  sections: ReaderSection[];
  paragraph_count: number;
  notice: string;
}

export type KnowledgeGapCategory =
  | "config_or_system"
  | "needs_profile"
  | "missing_document"
  | "candidate_but_refused"
  | "legacy_unknown";

export interface KnowledgeGap {
  question: string;
  asked: number;
  refused: number;
  clarify: number;
  last_asked: string | null;
  reason_code: string;
  suggestion: string;
  /** M4-B2：5 类互斥分类与评测候选关联（可选，保持旧测试向后兼容） */
  category?: KnowledgeGapCategory;
  gap_key?: string;
  sample_message_id?: number | null;
  eval_candidate_id?: number | null;
}

export interface KnowledgeGapResult {
  items: KnowledgeGap[];
  summary: {
    gap_count: number;
    refused_total: number;
    scope: string;
    note: string;
    days?: number | null;
    school_id?: number | null;
    school_attribution?: string;
    buckets?: Partial<Record<KnowledgeGapCategory, number>>;
  };
}

export type CommunityRoomKind =
  | "campus"
  | "national"
  | "campus_feed"
  | "national_feed"
  | "archived_orphan";

export type CommunityFeedScope = "campus" | "national";

export interface CommunityRoom {
  id: number;
  name: string;
  description: string;
  is_open?: boolean;
  online: number;
  last_seq?: number;
  room_kind?: CommunityRoomKind;
  school_id?: number | null;
  /** 可选概览字段：当前区域在线专注自习人数（缺省/异常为 null，前端显示暂不可用） */
  focus_online?: number | null;
  focus_scope?: CommunityFeedScope | string | null;
  degraded?: boolean;
}

export interface CommunityRestriction {
  reason: string;
  until: string | null;
}

export interface CommunityRoomsResponse {
  items: CommunityRoom[];
  restriction: CommunityRestriction | null;
  /** 兼容后端可选附加的概览在线专注字段（顶层默认仅含 items + restriction） */
  focus_online?: number | null;
  focus_scope?: CommunityFeedScope | string | null;
  degraded?: boolean;
}

export interface CommunityPresencePayload {
  online: number;
  focus_online?: number | null;
  focus_scope?: CommunityFeedScope | string | null;
  degraded?: boolean;
  server_time?: string;
}

export interface ChatMessage {
  id: number;
  room_id: number;
  room_seq: number;
  sender: { id: number; name: string; department: string };
  content: string;
  hidden: boolean;
  hidden_reason: string;
  reply_to: { id: number; name: string; content: string; hidden: boolean } | null;
  created_at: string;
  client_message_id: string;
  /** M4-B1 打卡动态可选投影字段（他人视角下 checkin_id 恒为 null/undefined） */
  anonymous?: boolean;
  is_self?: boolean;
  checkin_id?: number | null;
  share_version?: number;
  scope?: CommunityFeedScope;
}

export interface RoomEventPayload {
  seq: number;
  type: "message.created" | "message.hidden" | string;
  created_at?: string;
  message?: ChatMessage;
}

export interface RoomEventsResponse {
  items: RoomEventPayload[];
  through_seq: number;
  has_more: boolean;
}

export interface FeedCheckinShareInput {
  checkin_id: number;
  scope: CommunityFeedScope;
  share_text?: string | null;
  anonymous?: boolean;
}

export interface FeedCheckinShareResponse {
  message: ChatMessage;
  replayed?: boolean;
  share_version?: number;
  anonymous?: boolean;
  scope?: CommunityFeedScope;
}

export interface FeedCheckinRetractResponse {
  ok?: boolean;
  retracted?: boolean;
  message?: ChatMessage;
}

export interface AdminOverview {
  date: string;
  documents: number;
  published_versions: number;
  pending_versions: number;
  failed_tasks: number;
  pending_feedback: number;
  campus_conversations: number;
  metric_note: string;
  pending_list: { version_id: number; title: string; version_no: number; updated_at: string }[];
  failed_list: { task_id: number; version_id: number; title: string; error: string; updated_at: string }[];
}

export interface IngestionTaskRow {
  id: number;
  version_id: number;
  document_title: string;
  version_no: number;
  stage: string;
  status: string;
  attempt: number;
  progress: number;
  error_message: string;
  updated_at: string;
  can_retry?: boolean;
  is_dead_letter?: boolean;
}

export interface PersonalIngestionTask {
  id: number;
  version_id: number;
  stage: string;
  status: string;
  attempt: number;
  progress: number;
  error_message: string;
  updated_at: string;
  can_retry?: boolean;
  is_dead_letter?: boolean;
}

export interface PersonalDocumentUploadResponse {
  document: LibraryDocument;
  version: DocumentVersion;
  task_id: number;
  task: PersonalIngestionTask | null;
}

export interface AdminConversationRow {
  id: number;
  title: string;
  owner: string;
  owner_department: string;
  last_status: string | null;
  last_message_at: string;
  message_count: number;
}

export interface RetrievalRow {
  chunk_id: number;
  rank: number;
  raw_distance: number;
  selected: boolean;
}

/** 管理端只处理 legacy 校园会话（逐轮一律排除），引用恒为文档引用。 */
export interface AdminMessage extends Omit<Message, "citations"> {
  citations: DocumentCitation[];
  retrieval: RetrievalRow[];
}

export interface FeedbackRow {
  id: number;
  message_id: number;
  conversation_id?: number | null;
  question: string;
  answer_preview: string;
  rating: string;
  issue_type: string;
  comment: string;
  status: string;
  resolution: string;
  owner: string;
  created_at: string;
  /** M4-B2：可选已入评测候选编号 */
  eval_candidate_id?: number | null;
}

/* ---------- M4-B2 RAG 可观测指标与 Eval Candidate 评测闭环类型 ---------- */

export type RagDownvoteBucketKey = "incorrect" | "outdated" | "irrelevant" | "other" | "unknown";

export interface RagDownvoteBucket {
  count: number;
  rate: number | null;
}

export interface RagMetricsAggregate {
  qa_total: number;
  rag_attempts: number;
  answered_count: number;
  refused_count: number;
  clarify_count: number;
  error_count: number;
  cancelled_count: number;
  refusal_rate: number | null;
  retrieval_empty_rate: number | null;
  retrieval_executed_count: number;
  retrieval_empty_count: number;
  retrieval_unknown_count: number;
  downvote_rate: number | null;
  downvote_count: number;
  feedback_count: number;
  downvote_buckets: Record<RagDownvoteBucketKey, RagDownvoteBucket>;
  citation_open_rate: number | null;
  citation_count: number;
  citation_open_count: number;
  p95_latency_ms: number | null;
  p95_sample_count: number;
  p95_split_excluded_count: number;
  p95_missing_count: number;
}

export interface RagMetricsSeriesPoint extends RagMetricsAggregate {
  date: string;
}

export interface RagMetricsResponse {
  window: {
    days: number;
    timezone: string;
    start: string;
    end: string;
  };
  days?: number;
  timezone?: string;
  school_id: number | null;
  school_attribution: string;
  as_of?: string;
  summary: RagMetricsAggregate;
  series: RagMetricsSeriesPoint[];
  daily?: RagMetricsSeriesPoint[];
  reason_codes?: Array<{ code: string; count: number }>;
  definitions?: Record<string, string>;
  degraded: boolean;
}

export type EvalCandidateStatus =
  | "draft"
  | "needs_review"
  | "labelled"
  | "approved"
  | "exporting"
  | "export_failed"
  | "exported"
  | "rejected"
  | "retracted";

export type EvalExpectedStatus = "answered" | "refused" | "clarify" | "";

export interface EvalCandidate {
  id: number;
  school_id: number | null;
  school_scope_id: number;
  source_type: "manual" | "feedback" | "knowledge_gap" | string;
  source_ref: string;
  question_redacted: string;
  normalized_question: string;
  bad_answer_redacted: string;
  reason_code: string;
  issue_type: string;
  status: EvalCandidateStatus;
  expected_status: EvalExpectedStatus;
  expected_reason_code: string;
  golden_answer: string;
  gold_evidence_keys: string[];
  tags: string[];
  retrieval_meta?: Record<string, unknown>;
  redaction_report?: Record<string, unknown>;
  redaction_version: string;
  occurrence_count: number;
  reject_reason: string;
  version: number;
  created_by: number | null;
  reviewed_by: number | null;
  export_batch: string | null;
  export_error: string;
  created_at: string | null;
  updated_at: string | null;
  reviewed_at: string | null;
  exported_at: string | null;
  export_started_at: string | null;
}

export interface EvalCandidateList {
  items: EvalCandidate[];
  total: number;
  page: number;
  page_size: number;
}

export interface EvalExportBatch {
  exported_count: number;
  batch_id: string | null;
  filename: string | null;
  sha256?: string;
}

export interface EvalCandidatePatchInput {
  expected_version: number;
  status?: EvalCandidateStatus;
  question_redacted?: string;
  golden_answer?: string;
  expected_status?: "answered" | "refused" | "clarify";
  expected_reason_code?: string;
  gold_evidence_keys?: string[];
  tags?: string[];
  reject_reason?: string;
}

export interface ChatReportRow {
  id: number;
  message_id: number;
  message_preview: string;
  message_hidden: boolean;
  reporter: string;
  reason: string;
  status: string;
  resolution: string;
  created_at: string;
}

export interface ChatRestrictionRow {
  id: number;
  user_id: number;
  user_name: string;
  reason: string;
  until: string | null;
  revoked_at: string | null;
  created_at: string;
}

export interface AdminUserRow {
  id: number;
  name: string;
  username: string;
  department: string;
  grade: string;
}

export type AcademicImportKind = "schedule" | "grades";
export type AcademicImportScope = "partial" | "full";
export type AcademicImportFormat = "xlsx" | "csv" | "tsv" | "pdf" | "json" | "html";
export type AcademicImportSourceProfile = "p1_template" | "flexible_v1";

export interface AcademicScheduleRecord {
  course_name: string;
  teacher: string | null;
  location: string | null;
  weekday: number;
  section_start: number;
  section_end: number;
  weeks: number[];
  term: string;
}

export interface AcademicGradeRecord {
  course_name: string;
  course_kind: string | null;
  credit: string | number | null;
  score_raw: string;
  score_numeric: string | number | null;
  gpa: string | number | null;
  attempt_key: string;
  term: string;
}

export type AcademicImportRecord = AcademicScheduleRecord | AcademicGradeRecord;

export interface AcademicImportMeta {
  kind: AcademicImportKind;
  term: string;
  source_profile: AcademicImportSourceProfile;
  source_format: AcademicImportFormat;
  scope: AcademicImportScope;
  column_mapping?: Record<string, string | number>;
  confirmed_terms?: string[];
}

export interface AcademicImportTermGroup {
  term: string;
  record_count: number;
  warnings?: string[];
}

export interface AcademicImportPreviewedResponse {
  batch_id: number;
  status: "previewed";
  preview_hash: string;
  kind: AcademicImportKind;
  term: string;
  scope: AcademicImportScope;
  identity_status: string;
  adapter_version: string;
  base_revision: number;
  record_count: number;
  records: AcademicImportRecord[];
  warnings: string[];
  expires_at: string;
  terms?: string[];
  term_groups?: AcademicImportTermGroup[];
}

export interface AcademicImportNeedsMappingResponse {
  status: "needs_mapping";
  kind: AcademicImportKind;
  term?: string;
  source_format: AcademicImportFormat;
  detected_headers: string[];
  auto_mapping: Record<string, string | number | null>;
  required_fields: string[];
  optional_fields: string[];
  sample_rows: Array<Record<string, unknown> | string[]>;
  missing_fields: string[];
}

export type AcademicImportPreviewResponse = AcademicImportPreviewedResponse;

export type AcademicImportPreviewOrMappingResponse =
  | AcademicImportPreviewedResponse
  | AcademicImportNeedsMappingResponse;

export interface AcademicImportCommitRequest {
  expected_revision: number;
  preview_hash: string;
  idempotency_key: string;
  explicit_confirmation: true;
  scope: AcademicImportScope;
}

export interface AcademicImportCommitResponse {
  committed: true;
  record_count: number;
  revision: number;
  terms?: string[];
}

export interface AcademicTimetableMeeting {
  weekday: number;
  section_start: number;
  section_end: number;
  course_name: string;
  teacher: string | null;
  location: string | null;
  campus: string | null;
  weeks_csv: string;
  weeks: number[];
}

export interface AcademicBellSection {
  section_no: number;
  start_time: string;
  end_time: string;
}

export type AcademicCalendarEventKind = "holiday" | "suspension";

export interface AcademicCalendarOffDay {
  date: string;
  weekday: number;
  kind: AcademicCalendarEventKind;
  label: string | null;
}

export interface AcademicTimetableResponse {
  term: string;
  today: string;
  weekday: number;
  term_start_date: string | null;
  total_weeks: number | null;
  current_week: number | null;
  campus: string | null;
  sections: AcademicBellSection[];
  off_days: AcademicCalendarOffDay[];
  meetings: AcademicTimetableMeeting[];
}

export type SourceRef = {
  source_kind: "knowledge_version" | "academic_batch";
  source_id: number;
  label: string;
  scope: "campus" | "personal";
  publisher: string | null;
  source_url: string | null;
  file_name: string | null;
  file_sha256: string | null;
  captured_at: string | null;
  effective_at: string | null;
  expires_at: string | null;
  usable: boolean;
  availability_status: "usable" | "blocked_by_source";
  block_reason:
    | null
    | "source_deleted"
    | "source_withdrawn"
    | "source_expired"
    | "source_not_effective"
    | "source_unlinked";
};

export type GradeItem = {
  id: number;
  term: string;
  course_name: string;
  course_kind: string | null;
  credit: number | null;
  score_raw: string;
  score_numeric: number | null;
  gpa: number | null;
  attempt_key: string;
  created_at: string;
  source_ref: SourceRef;
};

export type GradeCourse = {
  course_name: string;
  attempt_count: number;
  effective_attempt_id: number;
  credit: number | null;
  score_numeric: number | null;
  gpa: number | null;
  source_ref: SourceRef;
};

export type GradesResponse = {
  term: string | null;
  items: GradeItem[];
  courses: GradeCourse[];
};

export type Verdict = "met" | "unmet" | "unknown";
export type ReasonCode = "rule_missing" | "source_blocked" | "grade_missing" | "rule_indeterminate";

export type RequirementItem = {
  id: string;
  title: string;
  status: Verdict;
  reason_code: ReasonCode | null;
  required: number | null;
  earned: number | null;
  deficit: number | null;
};

export type RequirementTotals = {
  required: number | null;
  earned: number | null;
  deficit: number | null;
};

export type GraduationBranch = {
  kind: "graduation" | "degree";
  status: Verdict;
  reason_code: ReasonCode | null;
  rule: { version_no: number; source_ref: SourceRef } | null;
  items: RequirementItem[];
  totals: RequirementTotals;
};

export type GraduationResponse = {
  student: { department: string; grade: string };
  graduation: GraduationBranch;
  degree: GraduationBranch;
};

export type RuleRequirementDraft = {
  id: string;
  title: string;
  kind: "credit_sum" | "gpa_avg";
  courses: string[];
  alternatives: string[];
  min_credit: number | null;
  min_gpa: number | null;
  pass_score: null;
};

export type RuleSavePayload = {
  department: string;
  grade: string;
  kind: "graduation" | "degree";
  source_version_id: number;
  rule_json: { requirements: RuleRequirementDraft[] };
};

export type RuleSaveResponse = {
  id: number;
  department: string;
  grade: string;
  kind: "graduation" | "degree";
  version_no: number;
  status: string;
  source_ref: SourceRef;
  updated_at: string;
};

/* ---------- M3-A Local-First / Sync / Offline Types ---------- */

export type SyncEntity =
  | "study_plan"
  | "study_task"
  | "focus_session"
  | "daily_checkin"
  | "user_preference"
  | "personal_wiki_page";

export type WikiDeleteReason = "user_delete" | "doc_delete" | "privacy_purge" | "";

export type SyncOpAction = "upsert" | "delete";

export interface SyncPushOp {
  op_id: string;
  entity: SyncEntity;
  client_uuid: string;
  action: SyncOpAction;
  base_version?: number;
  client_updated_at: string;
  payload: Record<string, unknown>;
}

export type SyncPushStatus =
  | "created"
  | "applied"
  | "applied_lww"
  | "conflict_server_won"
  | "rejected"
  | "already_deleted"
  | "purged"
  | "replayed"
  | "merged"
  | "deleted";

export interface SyncPullItem {
  entity: SyncEntity;
  client_uuid: string | null;
  server_id: number;
  version: number | null;
  sync_seq: number;
  deleted: boolean;
  deleted_at?: string | null;
  delete_reason?: WikiDeleteReason | null;
  payload: Record<string, unknown>;
}

export interface SyncPushResult {
  op_id: string;
  entity: SyncEntity;
  client_uuid: string;
  status: SyncPushStatus;
  code?: string;
  server_id?: number;
  server_version?: number | null;
  sync_seq?: number;
  server_client_uuid?: string | null;
  server_snapshot?: SyncPullItem;
}

export interface SyncPushResponse {
  results: SyncPushResult[];
  cursor: number | null;
  next_entity?: SyncEntity;
  next_id?: number;
}

export interface SyncPullResponse {
  items: SyncPullItem[];
  next_cursor: number;
  has_more: boolean;
  next_entity?: SyncEntity;
  next_id?: number;
}

export interface ConflictRecord {
  id: string;
  entity: SyncEntity;
  client_uuid: string;
  entity_title: string;
  reason: string;
  local_summary: string;
  server_summary: string;
  local_payload: Record<string, unknown>;
  server_payload: Record<string, unknown> | null;
  created_at: string;
  unread: boolean;
}

export interface OfflineSearchHit {
  doc_id: number;
  doc_title: string;
  scope: "personal" | "campus";
  version_no: number;
  section_id: string;
  section_heading: string;
  paragraph_id: number;
  page: number | null;
  locator_text: string;
  snippet: string;
  score: number;
  /** M3-D：区分切片命中与个人 Wiki 命中（缺省视为 chunk，向后兼容）。 */
  kind?: "chunk" | "wiki";
  wiki_slug?: string | null;
  wiki_client_uuid?: string | null;
}

export interface CachedUserProfile {
  id: number;
  username: string;
  role: "student" | "admin";
  display_name: string;
  department: string;
  grade: string;
  expired: boolean;
  workspace_id?: string;
  generation?: number;
  is_demo?: boolean;
  major?: string;
  graduation_year?: number | null;
  school_id?: number;
  school_name?: string;
  /** M4-A P1-01：历史兼容字段（首版桌面原生认证桥关闭，不再持久化明文令牌）。 */
  token_fingerprint?: string;
}

/* ---------- M3-B Settings, Calendar & Notifications Types ---------- */

export interface SettingsProfile {
  username: string;
  display_name: string;
  department: string;
  grade: string;
  role?: "student" | "admin";
  school_id: number | null;
  school_name: string | null;
  major: string;
  graduation_year: number | null;
  school_verified_type?: string;
  target_track?: string;
}

export interface SettingsProfilePatch {
  display_name?: string;
  department?: string;
  grade?: string;
  major?: string;
  graduation_year?: number | null;
}

export interface PreferencePeriod {
  section_no: number;
  start_time: string;
  end_time: string;
}

export interface UserPreferences {
  current_term: string;
  term_start_monday: string | null;
  gpa_scale: "4.0" | "5.0";
  custom_period_times_json: PreferencePeriod[];
  weekly_focus_target_minutes: number;
  pomodoro_minutes: number;
  short_break_minutes: number;
  long_break_minutes: number;
  auto_start_break: boolean;
  sound_enabled: boolean;
  default_task_minutes: number;
  conflict_alert_enabled: boolean;
  theme_mode: "system" | "light" | "dark";
  ui_density: "comfortable" | "compact";
  notify_before_class_minutes: number;
  notify_ddl_enabled: boolean;
  default_rag_scope: "all" | "campus" | "personal";
  web_search_policy: "ask" | "always" | "never";
  answer_style: "concise" | "detailed";
  version: number;
}

export type UserPreferencesPatch = Partial<Omit<UserPreferences, "version">>;

export type LlmMode = "mock" | "byok" | "local_gateway";
export type LlmByokPreset = "deepseek" | "qwen" | "siliconflow" | "openai" | "custom";
export type LlmLocalPreset = "magpie" | "ollama" | "lmstudio";
export type LlmPreset = LlmByokPreset | LlmLocalPreset;

export interface LlmSettings {
  mode: LlmMode;
  provider_preset: LlmPreset;
  base_url: string;
  model_name: string;
  api_key_mask: string;
  key_version: number;
  has_key: boolean;
}

export interface LlmPutPayload {
  mode: LlmMode;
  provider_preset?: LlmPreset;
  base_url?: string;
  model_name?: string;
  api_key?: string;
}

export interface LlmTestPayload {
  mode?: LlmMode;
  base_url?: string;
  model_name?: string;
  api_key?: string;
}

export interface LlmTestResponse {
  ok: boolean;
  model?: string;
  mode?: LlmMode;
  client_check_required?: boolean;
  code?: string;
}

export interface AcademicCalendarCurrentResponse {
  term: string | null;
  today: string;
  weekday: number;
  term_start_date: string | null;
  total_weeks: number | null;
  current_week: number | null;
  status: "unconfigured" | "before_term" | "in_term" | "after_term";
  source: "academic_calendar" | "none";
}

export type NotificationKind =
  | "ddl_due"
  | "class_soon"
  | "campus_doc"
  | "system";

export interface NotificationItem {
  id: number;
  kind: NotificationKind;
  title: string;
  body: string;
  link_path: string;
  meta: Record<string, unknown>;
  is_read: boolean;
  read_at: string | null;
  created_at: string;
}

export interface NotificationListResponse {
  items: NotificationItem[];
  unread_count: number;
  next_cursor: number | null;
  has_more: boolean;
}

export interface NotificationUnreadCountResponse {
  unread_count: number;
  by_kind: Record<NotificationKind, number>;
}

export interface NotificationReadResponse {
  ok: boolean;
  id: number;
  unread_count: number;
}

export interface NotificationReadAllResponse {
  ok: boolean;
  updated: number;
  unread_count: number;
}

/* ---------- M3-D Personal LLM-Wiki & PDF Original Reader Types ---------- */

export type WikiPageStatus = "fresh" | "edited" | "stale";

export interface PersonalWikiSourceRef {
  document_id: number;
  version_id: number;
  document_title?: string;
  version_no?: number;
  file_hash?: string;
  parser_version?: string;
  page?: number | null;
  locator_text?: string;
  excerpt?: string;
}

export interface PersonalWikiCandidateMeta {
  task_id?: number;
  compiled_at?: string;
  sources?: Array<{
    document_id: number;
    version_id: number;
    file_hash: string;
    parser_version?: string;
  }>;
}

export interface PersonalWikiPage {
  id: number;
  client_uuid: string;
  slug: string;
  title: string;
  category: string;
  body_md: string;
  backlinks_json: string[];
  status: WikiPageStatus;
  has_user_edits: boolean;
  has_pending_candidate: boolean;
  compiled_candidate_md?: string | null;
  compiled_candidate_meta?: PersonalWikiCandidateMeta | null;
  source_snapshot_hash?: string;
  source_document_ids?: number[];
  sources?: PersonalWikiSourceRef[];
  version: number;
  sync_seq?: number;
  delete_reason?: WikiDeleteReason | null;
  created_at: string;
  updated_at: string;
}

export type WikiCompileTaskStatus =
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "dead_letter"
  | "canceled";

export interface WikiCompilePageSummary {
  id: number;
  slug: string;
  title: string;
  status: WikiPageStatus;
}

export interface WikiCompileTask {
  id: number;
  status: WikiCompileTaskStatus;
  attempt: number;
  llm_calls_used: number;
  model_name: string;
  error_code: string | null;
  error_summary: string | null;
  result_summary: {
    published_pages?: WikiCompilePageSummary[];
    pending_candidates?: WikiCompilePageSummary[];
    skipped_deleted?: Array<{ id: number; slug?: string }>;
    total_pages?: number;
  };
  created_at: string;
  updated_at: string;
}

export interface WikiCompileInput {
  document_ids: number[];
  mode?: "rebuild" | "incremental";
  target_wiki_id?: number | null;
}

export interface WikiCompileResponse {
  task: WikiCompileTask;
  pages?: PersonalWikiPage[];
}

export interface WikiCreateInput {
  client_uuid?: string;
  slug?: string;
  title: string;
  category?: string;
  body_md: string;
  backlinks_json?: string[];
}

export interface WikiPatchInput {
  expected_version: number;
  slug?: string;
  title?: string;
  category?: string;
  body_md?: string;
  backlinks_json?: string[];
}

export interface WikiResolveCandidateInput {
  expected_version: number;
  resolution: "keep_mine" | "accept_candidate";
  append_mine?: boolean;
}

export interface WikiPlanPreviewInput {
  exam_date: string;
  daily_minutes: number;
  goal?: string;
  title?: string;
}

/* ---------- M4-A Split Local Gateway RAG Protocol Types ---------- */

export interface PrepareRetrievalEvidenceItem {
  chunk_id: number;
  version_id: number;
  rank: number;
  raw_distance: number;
  text?: string;
  title?: string;
  publisher?: string;
  version_no?: number;
  scope?: string;
  locator?: Record<string, unknown>;
}

export interface PrepareRetrievalResponse {
  status: "ready" | "replayed" | "answered" | "clarify" | "refused" | "error" | "cancelled";
  replayed: boolean;
  assistant?: Message | null;
  retrieval_ticket: string | null;
  client_request_id?: string;
  expires_at?: number;
  system_prompt?: string;
  user_prompt?: string;
  evidence?: PrepareRetrievalEvidenceItem[];
}

export interface CommitLocalAnswerRequest {
  retrieval_ticket: string;
  answer_text: string;
}

export interface CommitLocalAnswerResponse {
  user: Message | null;
  assistant: Message;
  replayed?: boolean;
}

