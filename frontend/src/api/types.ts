export interface User {
  id: number;
  username: string;
  role: "student" | "admin";
  display_name: string;
  department: string;
  grade: string;
}

export interface MeResponse {
  user: User;
  csrf_token: string;
  demo_mode: boolean;
  model_provider: string;
  app_name: string;
  school: string;
}

export interface Task {
  id: number;
  plan_id: number | null;
  plan_title: string | null;
  title: string;
  scheduled_date: string;
  estimated_minutes: number;
  priority: "low" | "normal" | "high";
  status: "todo" | "done" | "archived";
  version: number;
  completed_at: string | null;
  is_overdue: boolean;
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
  };
  streak: number;
}

export interface TodayResponse {
  date: string;
  weekday: string;
  tasks: Task[];
  unplanned: Task[];
  plans: Plan[];
  focus: FocusSession | null;
  checkin: Checkin | null;
  summary: Summary;
}

export interface Citation {
  citation_id: number;
  citation_no: number;
  title: string;
  publisher: string;
  version_no: number;
  locator_text: string;
  scope: string;
}

export interface Message {
  id: number;
  role: "user" | "assistant";
  content: string;
  answer_status: "answered" | "clarify" | "refused" | "error" | null;
  reason_code: string;
  created_at: string;
  citations: Citation[];
  feedback: { rating: string; issue_type: string; status: string } | null;
}

export interface Conversation {
  id: number;
  scope: "campus" | "personal" | "study";
  title: string;
  created_at: string;
  last_message_at: string;
  message_count: number | null;
}

export interface SourceDetail {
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
  };
  result: { href?: string; plan_id?: number; task_id?: number };
}

export interface AgentRunResult {
  run: {
    id: number;
    intent: string;
    status: string;
    reply: string;
    tools: string[];
    rounds: number;
  };
  action: AgentAction | null;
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

export interface AdminMessage extends Message {
  retrieval: RetrievalRow[];
}

export interface FeedbackRow {
  id: number;
  message_id: number;
  question: string;
  answer_preview: string;
  rating: string;
  issue_type: string;
  comment: string;
  status: string;
  resolution: string;
  owner: string;
  created_at: string;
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
