import type {
  ConflictRecord,
  LibraryDocument,
  ReaderDocument,
  SyncEntity,
  SyncOpAction,
  WikiDeleteReason,
  WikiPageStatus,
} from "../api/types";

export interface LocalStudyPlan {
  client_uuid: string;
  server_id: number | null;
  local_id: number;
  title: string;
  goal: string;
  start_date: string;
  end_date: string;
  daily_minutes: number;
  status: "active" | "archived";
  version: number | null;
  sync_seq: number;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
  local_pending: number;
}

export interface LocalStudyTask {
  client_uuid: string;
  server_id: number | null;
  local_id: number;
  plan_client_uuid: string | null;
  plan_server_id: number | null;
  title: string;
  scheduled_date: string;
  planned_start_time: string | null;
  estimated_minutes: number;
  priority: "low" | "normal" | "high";
  status: "todo" | "done" | "archived";
  kind: "task" | "deadline";
  due_at: string | null;
  completed_at: string | null;
  version: number | null;
  sync_seq: number;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
  local_pending: number;
}

export interface LocalFocusInterval {
  start_at: string;
  end_at: string;
}

export interface LocalFocusSession {
  client_uuid: string;
  server_id: number | null;
  local_id: number;
  task_client_uuid: string | null;
  task_server_id: number | null;
  task_title: string | null;
  status: "running" | "paused" | "completed" | "cancelled";
  target_minutes: number;
  started_at: string;
  ended_at: string | null;
  last_resumed_at: string | null;
  accumulated_seconds: number;
  intervals: LocalFocusInterval[];
  version: number | null;
  sync_seq: number;
  created_at: string;
  local_pending: number;
}

export interface LocalDailyCheckin {
  local_date: string;
  client_uuid: string;
  server_id: number | null;
  note: string;
  share_note: boolean;
  sync_seq: number;
  created_at: string;
  local_pending: number;
}

export interface LocalPreferencePeriod {
  section_no: number;
  start_time: string;
  end_time: string;
}

export interface LocalUserPreference {
  key: "singleton";
  server_id: number | null;
  current_term: string;
  term_start_monday: string | null;
  gpa_scale: "4.0" | "5.0";
  custom_period_times_json: LocalPreferencePeriod[];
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
  version: number | null;
  sync_seq: number;
  updated_at: string;
  local_pending: number;
}

export type OutboxStatus = "pending" | "failed_permanent" | "reconciling";

export interface OutboxOp {
  seq?: number;
  op_id: string;
  entity: SyncEntity;
  client_uuid: string;
  action: SyncOpAction;
  base_version?: number;
  client_updated_at: string;
  payload: Record<string, unknown>;
  status: OutboxStatus;
  attempt_count: number;
  retry_count: number;
  next_retry_at: number;
  last_error: string | null;
  created_at: string;
  entity_title: string;
  reconcile_sync_seq: number | null;
}

export type SyncMetaKey =
  | "owner_user_id"
  | "cursor"
  | "cursor_entity"
  | "cursor_id"
  | "pref_client_uuid"
  | "last_synced_at"
  | "conflicts"
  | "next_local_id"
  | "auth_epoch";

export interface SyncMetaEntry {
  key: SyncMetaKey;
  value: unknown;
}

export interface CachedDocument {
  doc_id: number;
  scope: "personal" | "campus";
  title: string;
  category: string;
  updated_at: string;
  cached_at: string;
  char_count: number;
  version_id: number | null;
  version_no: number | null;
  meta: LibraryDocument | null;
  reader: ReaderDocument | null;
}

export interface CachedSearchChunk {
  chunk_key: string;
  doc_id: number;
  version_id: number;
  scope: "personal" | "campus";
  doc_title: string;
  version_no: number;
  section_id: string;
  section_heading: string;
  paragraph_id: number;
  page: number | null;
  locator_text: string;
  text: string;
}

export interface CachedSnapshot {
  cache_key: string;
  updated_at: string;
  data: unknown;
}

export interface LocalPersonalWikiPage {
  client_uuid: string;
  server_id: number | null;
  local_id: number;
  slug: string;
  title: string;
  category: string;
  body_md: string;
  backlinks_json: string[];
  status: WikiPageStatus;
  has_user_edits: boolean;
  has_pending_candidate: boolean;
  source_document_ids: number[];
  version: number | null;
  sync_seq: number;
  deleted_at: string | null;
  delete_reason: WikiDeleteReason | null;
  created_at: string;
  updated_at: string;
  local_pending: number;
}

export interface OfflinePdfBlob {
  /** `${doc_id}:${version_id}` */
  blob_key: string;
  doc_id: number;
  version_id: number;
  scope: "personal" | "campus";
  title: string;
  etag: string | null;
  byte_length: number;
  cached_at: string;
  data: ArrayBuffer;
}

export type { ConflictRecord };
