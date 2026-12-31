/**
 * F02-02 项目层 API（codex/0016-project 契约）+ F02-03 逐轮发送（0017 turns 契约）。
 *
 * - 项目：GET/POST /projects，GET/PATCH /projects/{p}（expected_revision，409 REVISION_CONFLICT）
 * - 来源意向：GET/PUT /projects/{p}/sources（整体替换，空数组清空）
 * - 候选：GET /projects/{p}/context-options?q&kinds&cursor&limit
 * - 逐轮：POST /conversations/{id}/turns?project_id={p}（独立、在线、非流式）
 *
 * context-options 宽松解析且永不抛出：字段缺失、旧后端、离线都降级为空列表 + degraded，
 * 供 @ 选择器在失败时继续可用。其余接口失败照常抛 ApiError，由调用方决定回退。
 */
import { api, ApiError } from "./client";
import { normalizeCitationId } from "./citations";
import type { Conversation, Message, TurnPublicContext, TurnResponse } from "./types";

export type ProjectSourceKind = "file" | "pack" | "session";
export const PROJECT_SOURCE_KINDS: readonly ProjectSourceKind[] = ["file", "pack", "session"];
export type ProjectSourceMode = "default" | "fixed";

export interface Project {
  id: number;
  name: string;
  description: string;
  is_default: boolean;
  revision: number;
  created_at: string;
  updated_at: string;
}

export interface ProjectSource {
  kind: ProjectSourceKind;
  source_id: string;
  version: string;
  mode: ProjectSourceMode;
  /** 后端 sources 列表不一定带标题；缺省时由调用方用候选标题补。 */
  title?: string;
}

export interface ProjectSourcesResult {
  project_id: number;
  revision: number;
  items: ProjectSource[];
}

export interface ContextOption {
  kind: ProjectSourceKind;
  source_id: string;
  version: string;
  title: string;
  /** 归属：后端可选字段；缺省时由调用方回退为当前项目名。 */
  owner: string;
  /** 预览：后端可选字段；缺省为空。 */
  preview: string;
}

export interface ContextOptionsResult {
  items: ContextOption[];
  nextCursor: string | null;
  degraded: boolean;
  message: string;
}

export interface ContextOptionsQuery {
  q?: string;
  kinds?: readonly ProjectSourceKind[];
  cursor?: string | null;
  limit?: number;
  signal?: AbortSignal;
}

export const KIND_LABELS: Record<ProjectSourceKind, string> = {
  file: "文件",
  pack: "知识包",
  session: "会话",
};

export const SCOPE_LABELS: Record<string, string> = { personal: "个人资料", campus: "校园资料", project: "当前项目" };
export function formatScopeLabel(raw: string): string {
  const key = (raw || "").trim();
  if (!key) return "";
  return Object.prototype.hasOwnProperty.call(SCOPE_LABELS, key) ? SCOPE_LABELS[key] : "其他";
}

/**
 * 归属展示（渲染层用）：纯英文的 scope 键翻译成中文，未知键显示「其他」，不把英文原样漏到界面；
 * 解析层已格式化过的中文标签与项目名原样显示。空值返回空串，由调用方回退「当前项目」。
 */
export function formatOwnerLabel(raw: string): string {
  const key = (raw || "").trim();
  if (!key) return "";
  if (!/^[\x20-\x7E]+$/.test(key)) return key;
  return formatScopeLabel(key);
}

function rec(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function text(value: unknown, fallback = ""): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return fallback;
}

function positiveInt(value: unknown): number | null {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isInteger(n) && n > 0 ? n : null;
}

function isKind(value: unknown): value is ProjectSourceKind {
  return value === "file" || value === "pack" || value === "session";
}

function isMode(value: unknown): value is ProjectSourceMode {
  return value === "default" || value === "fixed";
}

function itemsOf(raw: unknown): unknown[] {
  if (Array.isArray(raw)) return raw;
  const items = rec(raw).items;
  return Array.isArray(items) ? items : [];
}

export function parseProject(raw: unknown): Project | null {
  const r = rec(raw);
  const id = positiveInt(r.id);
  if (id === null) return null;
  return {
    id,
    name: text(r.name).trim() || "未命名项目",
    description: text(r.description),
    is_default: r.is_default === true,
    revision: positiveInt(r.revision) ?? 1,
    created_at: text(r.created_at),
    updated_at: text(r.updated_at),
  };
}

export function parseProjectList(raw: unknown): Project[] {
  return itemsOf(raw)
    .map(parseProject)
    .filter((p): p is Project => p !== null);
}

export function parseSource(raw: unknown): ProjectSource | null {
  const r = rec(raw);
  if (!isKind(r.kind) || !text(r.source_id)) return null;
  return {
    kind: r.kind,
    source_id: text(r.source_id),
    version: text(r.version),
    mode: isMode(r.mode) ? r.mode : "default",
    title: text(r.title).trim() || undefined,
  };
}

export function parseSourcesResult(raw: unknown, fallbackProjectId: number): ProjectSourcesResult {
  const r = rec(raw);
  // 来源版本是写入和逐轮发送的并发前置条件，不能猜测成初始版本。
  const revision = r.revision;
  if (
    typeof revision !== "number" || !Number.isInteger(revision) || revision < 1 || revision > 2 ** 31 - 1 ||
    (r.project_id !== undefined && r.project_id !== fallbackProjectId) || !Array.isArray(r.items)
  ) {
    throw new Error("项目资料清单或版本无效，请重新加载");
  }
  return {
    project_id: fallbackProjectId,
    revision,
    items: itemsOf(r.items)
      .map(parseSource)
      .filter((s): s is ProjectSource => s !== null),
  };
}

export function parseContextOption(raw: unknown): ContextOption | null {
  const r = rec(raw);
  if (!isKind(r.kind) || !text(r.source_id)) return null;
  return {
    kind: r.kind,
    source_id: text(r.source_id),
    version: text(r.version),
    title: text(r.title).trim() || "未命名资料",
    owner:
      text(r.owner).trim() ||
      text(r.owner_label).trim() ||
      text(r.scope_label).trim() ||
      text(r.project_name).trim() ||
      formatScopeLabel(text(r.scope)),
    preview:
      text(r.preview).trim() ||
      text(r.snippet).trim() ||
      text(r.locator_text).trim() ||
      text(r.path).trim(),
  };
}

export function parseContextOptions(raw: unknown): { items: ContextOption[]; nextCursor: string | null } {
  const r = rec(raw);
  return {
    items: itemsOf(r.items)
      .map(parseContextOption)
      .filter((o): o is ContextOption => o !== null),
    nextCursor: text(r.next_cursor) || null,
  };
}

function parseConversations(raw: unknown): Conversation[] {
  return itemsOf(raw).filter((item): item is Conversation => positiveInt(rec(item).id) !== null);
}

/* ---------------- F02-03 逐轮（Turn） ---------------- */

export interface TurnSourceInput {
  kind: ProjectSourceKind;
  source_id: string;
  version: string;
  mode: ProjectSourceMode;
}

export interface TurnInput {
  /** 幂等键：4～64 字符，不裁剪、不改写；网络未知后的对账必须复用原值。 */
  client_request_id: string;
  content: string;
  expected_revision: number;
  /** 本轮全部选择；服务端不追加项目默认或其他知识库内容。 */
  sources: TurnSourceInput[];
}

/** 非流式逐轮生成的上限：模型生成可能超过桌面端默认 15 秒，超时按「结果未知」对账。 */
export const TURN_TIMEOUT_MS = 180_000;

/** 引用元素必须是对象且带合法编号（文档正整数或 `s-{turn_id}-{citation_no}`）；坏元素直接丢弃，不让渲染层抛错。 */
function isCitationLike(value: unknown): boolean {
  const r = rec(value);
  return positiveInt(r.citation_no) !== null && normalizeCitationId(r.citation_id) !== "";
}

function parseMessage(raw: unknown, role: "user" | "assistant"): Message | null {
  const r = rec(raw);
  if (positiveInt(r.id) === null || r.role !== role || typeof r.content !== "string") return null;
  return {
    id: positiveInt(r.id)!,
    role,
    request_id: typeof r.request_id === "string" ? r.request_id : null,
    content: r.content,
    answer_status: (r.answer_status ?? null) as Message["answer_status"],
    reason_code: text(r.reason_code),
    created_at: text(r.created_at),
    citations: (Array.isArray(r.citations) ? r.citations.filter(isCitationLike) : []) as Message["citations"],
    feedback: (r.feedback ?? null) as Message["feedback"],
    ...(r.masked === true ? { masked: true } : {}),
    ...(typeof r.mask_reason === "string" ? { mask_reason: r.mask_reason } : {}),
  };
}

function parseTurnContext(raw: unknown): TurnPublicContext | null {
  if (raw === null || raw === undefined) return null;
  const list = itemsOf(rec(raw).sources);
  const sources = list.flatMap((item) => {
    const r = rec(item);
    if (!isKind(r.kind) || !text(r.source_id) || !text(r.version)) return [];
    return [{
      kind: r.kind,
      source_id: text(r.source_id),
      version: text(r.version),
      mode: isMode(r.mode) ? r.mode : "default",
      used: r.used === true,
    }];
  });
  return { sources };
}

/**
 * 200 响应必须是完整 Turn：定位信息、两条消息与公开上下文齐全。
 * 形状不合法时抛 status=0 的 ApiError，由调用方按「结果未知」沿用原请求号对账，不换键重发。
 */
export function parseTurnResponse(raw: unknown): TurnResponse {
  const r = rec(raw);
  const turn = rec(r.turn);
  const id = positiveInt(turn.id);
  const conversationId = positiveInt(turn.conversation_id);
  const projectId = positiveInt(turn.project_id);
  const revision = positiveInt(turn.project_revision);
  const requestId = text(turn.client_request_id);
  const user = parseMessage(r.user, "user");
  const assistant = parseMessage(r.assistant, "assistant");
  if (
    id === null ||
    conversationId === null ||
    projectId === null ||
    revision === null ||
    !requestId ||
    !user ||
    !assistant ||
    typeof r.replayed !== "boolean"
  ) {
    throw new ApiError("TURN_RESPONSE_INVALID", "逐轮响应格式无效，需沿用原请求号对账", 0);
  }
  return {
    turn: {
      id,
      conversation_id: conversationId,
      project_id: projectId,
      client_request_id: requestId,
      project_revision: revision,
      created_at: text(turn.created_at),
    },
    user,
    assistant,
    context: parseTurnContext(r.context),
    replayed: r.replayed,
  };
}

/**
 * 逐轮发送与对账共用同一 POST：重放不新增路由。
 * 只提交本轮最终清单，不带 `only_selected`（服务端 extra="forbid"）。
 */
export async function sendTurn(
  conversationId: number,
  projectId: number,
  input: TurnInput,
  options: { signal?: AbortSignal } = {},
): Promise<TurnResponse> {
  const raw = await api<unknown>(withProjectQuery(`/conversations/${conversationId}/turns`, projectId), {
    method: "POST",
    body: {
      client_request_id: input.client_request_id,
      content: input.content,
      expected_revision: input.expected_revision,
      sources: input.sources.map((source) => ({
        kind: source.kind,
        source_id: source.source_id,
        version: source.version,
        mode: source.mode,
      })),
    },
    signal: options.signal,
    timeoutMs: TURN_TIMEOUT_MS,
  });
  return parseTurnResponse(raw);
}

function newKey(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === "function") return c.randomUUID();
  return `folio-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export async function listProjects(): Promise<Project[]> {
  return parseProjectList(await api<unknown>("/projects"));
}

export async function createProject(name: string, description = ""): Promise<Project> {
  const project = parseProject(
    await api<unknown>("/projects", {
      method: "POST",
      body: { name, description },
      headers: { "X-Idempotency-Key": newKey() },
    }),
  );
  if (!project) throw new Error("项目创建结果无效");
  return project;
}

export async function getProject(projectId: number): Promise<Project> {
  const project = parseProject(await api<unknown>(`/projects/${projectId}`));
  if (!project) throw new Error("项目不存在或已不可访问");
  return project;
}

export async function patchProject(
  projectId: number,
  input: { expected_revision: number; name?: string; description?: string },
): Promise<Project> {
  const project = parseProject(
    await api<unknown>(`/projects/${projectId}`, {
      method: "PATCH",
      body: input,
      headers: { "X-Idempotency-Key": newKey() },
    }),
  );
  if (!project) throw new Error("项目更新结果无效");
  return project;
}

export async function getProjectSources(projectId: number): Promise<ProjectSourcesResult> {
  return parseSourcesResult(await api<unknown>(`/projects/${projectId}/sources`), projectId);
}

export async function replaceProjectSources(
  projectId: number,
  input: { expected_revision: number; sources: ProjectSource[] },
): Promise<ProjectSourcesResult> {
  const body = {
    expected_revision: input.expected_revision,
    sources: input.sources.map((s) => ({
      kind: s.kind,
      source_id: s.source_id,
      version: s.version,
      mode: s.mode,
    })),
  };
  return parseSourcesResult(
    await api<unknown>(`/projects/${projectId}/sources`, {
      method: "PUT",
      body,
      headers: { "X-Idempotency-Key": newKey() },
    }),
    projectId,
  );
}

/** 候选列表：永不抛出，失败/离线降级为空列表。 */
export async function listContextOptions(
  projectId: number,
  query: ContextOptionsQuery = {},
): Promise<ContextOptionsResult> {
  const params = new URLSearchParams();
  const q = (query.q || "").trim();
  if (q) params.set("q", q);
  if (query.kinds && query.kinds.length) params.set("kinds", query.kinds.join(","));
  if (query.cursor) params.set("cursor", query.cursor);
  if (query.limit) params.set("limit", String(query.limit));
  const qs = params.toString();
  try {
    const raw = await api<unknown>(
      `/projects/${projectId}/context-options${qs ? `?${qs}` : ""}`,
      { signal: query.signal, timeoutMs: 8_000 },
    );
    const parsed = parseContextOptions(raw);
    return { ...parsed, degraded: false, message: "" };
  } catch (err) {
    return {
      items: [],
      nextCursor: null,
      degraded: true,
      message: err instanceof Error ? err.message : "资料候选暂不可用",
    };
  }
}

export async function listProjectConversations(projectId: number): Promise<Conversation[]> {
  return parseConversations(await api<unknown>(`/conversations?project_id=${projectId}`));
}

/**
 * 项目内逐轮会话（F02-03 §1.3 A 方案）：固定提交 `project_id` + `context_mode="per_turn"` + `scope="project"`。
 * `idempotencyKey` 由调用方在「创建结果未知」时复用，同键同标题同项目按创建重放返回原会话。
 */
export async function createProjectConversation(
  projectId: number,
  input: { title?: string; idempotencyKey?: string } = {},
): Promise<Conversation> {
  const body: Record<string, unknown> = {
    project_id: projectId,
    context_mode: "per_turn",
    scope: "project",
  };
  if (input.title) body.title = input.title;
  return api<Conversation>("/conversations", {
    method: "POST",
    body,
    headers: { "X-Idempotency-Key": input.idempotencyKey || newKey() },
  });
}

/**
 * 旧深链 /assistant/:id 的归属定位：
 * - legacy 会话可直读（不带 project_id），有 project_id 即归属；
 * - per_turn 会话直读按契约 404（必须带 project_id），此时逐个项目查会话列表定位。
 * 任何失败都返回 null，由调用方保持旧深链可用。
 */
export async function findConversationProject(conversationId: number): Promise<number | null> {
  try {
    const data = await api<{ conversation?: { project_id?: number | null } }>(
      `/conversations/${conversationId}`,
    );
    const projectId = data?.conversation?.project_id;
    if (typeof projectId === "number" && projectId > 0) return projectId;
    return null;
  } catch {
    /* per_turn 会话或不可访问：继续在项目里找 */
  }
  try {
    for (const project of await listProjects()) {
      const items = await listProjectConversations(project.id);
      if (items.some((item) => item.id === conversationId)) return project.id;
    }
  } catch {
    /* 兼容回退 */
  }
  return null;
}

/** 项目模式下的会话级请求统一带上 project_id（同所有者跨项目一律 404）。 */
export function withProjectQuery(path: string, projectId: number | null): string {
  if (projectId === null) return path;
  return `${path}${path.includes("?") ? "&" : "?"}project_id=${projectId}`;
}
