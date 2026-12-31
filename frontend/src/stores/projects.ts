/**
 * F02-02 项目层状态 + F02-03（0017）按轮授权的状态隔离。
 *
 * 边界：
 * - 项目默认写入后端（PUT /projects/{p}/sources，带 expected_revision）。
 * - 本轮、会话固定、仅用所选资料、本轮加入标记与草稿只留在本机，按
 *   `workspace_id / generation / project_id / conversation_id` 隔离；新会话用唯一临时槽，
 *   创建成功后迁到真实会话 ID。
 * - 工作区或代次变化一律清空旧状态，旧缓存不迁入新代次。
 * - 候选缓存绑定工作区、代次、项目、来源与版本；项目默认来源只在当前项目内共享。
 * - 任何请求失败都不抛给界面：列表保持可用并给出 error 文案。
 */
import { computed, reactive, ref, watch } from "vue";
import { defineStore } from "pinia";
import { ApiError } from "../api/client";
import {
  createProject as apiCreateProject,
  createProjectConversation,
  getProjectSources,
  listContextOptions,
  listProjectConversations,
  listProjects,
  replaceProjectSources,
  PROJECT_SOURCE_KINDS,
  type ContextOption,
  type Project,
  type ProjectSource,
  type ProjectSourceKind,
  type ProjectSourcesResult,
  type TurnSourceInput,
} from "../api/projects";
import type { Conversation } from "../api/types";
import { useAuth } from "./auth";

export type ContextState = "turn" | "session" | "project";
export type ContextMode = "default" | "fixed";

export interface ContextItem {
  kind: ProjectSourceKind;
  source_id: string;
  version: string;
  title: string;
  owner: string;
  preview: string;
  state: ContextState;
  /** 本轮提交时的 mode；会话固定为 fixed，本轮与项目默认为 default。 */
  mode?: ContextMode;
}

export interface PinnedSession {
  id: number;
  projectId: number;
}

/** 同一来源同时存在多个版本：必须由用户明确选择，不静默替换（§3.1）。 */
export interface VersionConflict {
  key: string;
  title: string;
  candidates: { version: string; state: ContextState; mode: ContextMode }[];
}

/** 发送时的选择归属仅用于本机对账与刷新，不发送给服务端。 */
export interface TurnSelection {
  sources: TurnSourceInput[];
  origins: ContextItem[];
  includedDefaults: { key: string; token: number }[];
}

export interface TurnPending extends TurnSelection {
  slot: string;
  workspace: string;
  projectId: number;
  conversationId: number;
  content: string;
  clientRequestId: string;
  optimisticId: number;
  expectedRevision: number;
  unknown: boolean;
  restored?: { edit: number; previous: string };
}

export interface TurnRefreshPlan {
  /** 只处理原提交清单中明确标识的状态和版本，禁止按刷新后的可见性猜测归属。 */
  origins: Pick<ContextItem, "kind" | "source_id" | "version" | "state">[];
  /** 用户明确确认改用的新版本。 */
  updates: { key: string; kind: ProjectSourceKind; source_id: string; version: string; title?: string }[];
  /** 已不可用，或过期 default 未确认新版的来源。 */
  removes: string[];
}

export const CONTEXT_STATE_LABELS: Record<ContextState, string> = {
  turn: "本轮",
  session: "会话固定",
  project: "项目默认",
};

export function contextKey(item: { kind: string; source_id: string }): string {
  return `${item.kind}:${item.source_id}`;
}

/** 同一来源多状态并存时的展示优先级：会话固定 > 本轮 > 项目默认（本地显式选择不被项目默认覆盖）。 */
const STATE_RANK: Record<ContextState, number> = { session: 3, turn: 2, project: 1 };

/** 提交 mode：会话固定用 fixed；本轮与项目默认用 default。 */
export function contextModeOf(item: Pick<ContextItem, "state" | "mode">): ContextMode {
  if (item.mode === "fixed" || item.mode === "default") return item.mode;
  return item.state === "session" ? "fixed" : "default";
}

function messageOf(err: unknown, fallback: string): string {
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

function readJson<T>(key: string, fallback: T): T {
  if (!key || typeof localStorage === "undefined") return fallback;
  try {
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : fallback;
  } catch {
    return fallback;
  }
}

function writeJson(key: string, value: unknown): void {
  if (!key || typeof localStorage === "undefined") return;
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* 本地存储不可用：退化为仅内存 */
  }
}

function isContextItem(value: unknown): value is ContextItem {
  if (!value || typeof value !== "object") return false;
  const v = value as Record<string, unknown>;
  return (
    (v.kind === "file" || v.kind === "pack" || v.kind === "session") &&
    typeof v.source_id === "string" &&
    typeof v.version === "string" &&
    typeof v.title === "string" &&
    (v.state === "turn" || v.state === "session" || v.state === "project") &&
    (v.mode === undefined || v.mode === "default" || v.mode === "fixed")
  );
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function newToken(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === "function") return c.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

function itemListMap(value: unknown, owned: (key: string) => boolean): Record<string, ContextItem[]> {
  const source = (value && typeof value === "object" ? value : {}) as Record<string, unknown>;
  const next: Record<string, ContextItem[]> = {};
  for (const [key, list] of Object.entries(source)) {
    if (owned(key) && Array.isArray(list)) next[key] = list.filter(isContextItem);
  }
  return next;
}

function stringListMap(value: unknown, owned: (key: string) => boolean): Record<string, string[]> {
  const source = (value && typeof value === "object" ? value : {}) as Record<string, unknown>;
  const next: Record<string, string[]> = {};
  for (const [key, list] of Object.entries(source)) {
    if (owned(key)) next[key] = stringList(list);
  }
  return next;
}

export const useProjects = defineStore("folio-projects", () => {
  const projects = ref<Project[]>([]);
  const loading = ref(false);
  const loaded = ref(false);
  const error = ref("");
  const creating = ref(false);

  const dataProjectId = ref<number | null>(null);
  const sessions = ref<Conversation[]>([]);
  const sources = ref<ProjectSource[]>([]);
  const sourcesRevision = ref(0);
  /** 当前项目的来源清单与 revision 是否来自一次成功读取；否则禁止发送。 */
  const sourcesReady = ref(false);
  const dataError = ref("");
  const sourcesError = ref("");
  /** 项目版本或来源版本已变化、尚未经用户确认：禁止发送。 */
  const refreshRequired = ref(false);
  let dataSeq = 0;
  let dataLoading: { projectId: number; seq: number; promise: Promise<void> } | null = null;

  const pinned = ref<PinnedSession[]>([]);
  /** 槽键（工作区:代次:项目:会话）→ 本轮选择。 */
  const turnItems = ref<Record<string, ContextItem[]>>({});
  /** 槽键 → 会话固定。 */
  const sessionPins = ref<Record<string, ContextItem[]>>({});
  /** 槽键 → 「仅用所选资料」。 */
  const onlySelectedBySlot = ref<Record<string, boolean>>({});
  /** 槽键 → 开启「仅用所选资料」时用户显式加入本轮的项目默认项。 */
  const defaultIncludes = ref<Record<string, string[]>>({});
  /** 槽键 → 来源键 → 用户明确选定的版本（多版本并存时的显式选择）。 */
  const versionPicks = ref<Record<string, Record<string, string>>>({});
  /** 槽键 → 草稿（仅内存，不落盘）。 */
  const drafts = ref<Record<string, string>>({});
  // 组件卸载后仍须按原键对账。仅保存在当前 Pinia 实例，绝不写入 localStorage。
  const pendingTurns = reactive(new Map<string, TurnPending>());
  const pendingCreates = new Map<string, { title: string; key: string; busy: boolean }>();
  const draftEdits = new Map<string, number>();
  const inclusionTokens = new Map<string, number>();
  let editSequence = 0;
  let workspaceEpoch = 0;
  /** 完整归属键（工作区:代次:项目:类型:来源:版本）→ 候选。 */
  const optionCache = ref<Record<string, ContextOption>>({});
  /** 同一来源最近一次候选，仅用于补标题与归属展示，不参与选版。 */
  const latestOptions = ref<Record<string, ContextOption>>({});
  /** 项目 → 当前新会话临时槽令牌（不进入响应式状态）。 */
  const newSlots = new Map<number, string>();
  /** 槽位变化计数：临时槽轮换、迁移或清空后，界面据此重新绑定草稿。 */
  const slotEpoch = ref(0);
  let persistChain: Promise<void> = Promise.resolve();
  // 写队列中只保存单次意向，执行时在最新已确认的清单上合并。
  let confirmedSources: ProjectSource[] = [];
  const edits = new Set<{ key: string; item?: ProjectSource }>();
  let localLoadedFor = "";
  let loadedStamp = "";

  const defaultProject = computed<Project | null>(
    () => projects.value.find((p) => p.is_default) ?? projects.value[0] ?? null,
  );

  function projectById(id: number | null): Project | null {
    if (id === null) return null;
    return projects.value.find((p) => p.id === id) ?? null;
  }

  /* ---------------- 工作区与槽 ---------------- */

  const auth = useAuth();
  function workspaceIdentity(): string {
    return `${workspaceStamp()}:${workspaceEpoch}`;
  }

  function workspaceStamp(): string {
    return `${auth.workspaceId || ""}:${auth.generation || 0}`;
  }

  function storageKey(): string {
    if (!auth.workspaceId || !auth.generation) return "";
    return `folio.ctx.v2.${auth.workspaceId}.${auth.generation}`;
  }

  function isOwnedSlot(key: string): boolean {
    return key.startsWith(`${workspaceStamp()}:`);
  }

  function clearSelectionState() {
    pinned.value = [];
    turnItems.value = {};
    sessionPins.value = {};
    onlySelectedBySlot.value = {};
    defaultIncludes.value = {};
    versionPicks.value = {};
    drafts.value = {};
    draftEdits.clear();
    inclusionTokens.clear();
    pendingCreates.clear();
    pendingTurns.clear();
    optionCache.value = {};
    latestOptions.value = {};
    newSlots.clear();
    slotEpoch.value += 1;
  }

  function loadLocal() {
    const stamp = workspaceStamp();
    if (stamp !== loadedStamp) {
      // 同步校验也覆盖非响应式的身份来源。
      if (loadedStamp) resetLocal();
      else clearSelectionState();
      loadedStamp = stamp;
    }
    const key = storageKey();
    if (!key || key === localLoadedFor) return;
    localLoadedFor = key;
    const raw = readJson<Record<string, unknown>>(key, {});
    const pins = Array.isArray(raw.pinned) ? raw.pinned : [];
    pinned.value = pins
      .map((p) => ({ id: Number((p as PinnedSession)?.id), projectId: Number((p as PinnedSession)?.projectId) }))
      .filter((p) => Number.isInteger(p.id) && p.id > 0 && Number.isInteger(p.projectId) && p.projectId > 0);
    // 临时槽令牌只在本机内存有效：重开后不恢复任何新会话临时槽，避免复用旧的 "new"。
    const keep = (key: string) => isOwnedSlot(key) && !/:n[^:]*$/.test(key);
    turnItems.value = itemListMap(raw.turn, keep);
    sessionPins.value = itemListMap(raw.session, keep);
    defaultIncludes.value = stringListMap(raw.includes, keep);
    const only = (raw.only && typeof raw.only === "object" ? raw.only : {}) as Record<string, unknown>;
    const nextOnly: Record<string, boolean> = {};
    for (const [k, v] of Object.entries(only)) if (v === true && keep(k)) nextOnly[k] = true;
    onlySelectedBySlot.value = nextOnly;
    const picks = (raw.picks && typeof raw.picks === "object" ? raw.picks : {}) as Record<string, unknown>;
    const nextPicks: Record<string, Record<string, string>> = {};
    for (const [k, v] of Object.entries(picks)) {
      if (!keep(k) || !v || typeof v !== "object") continue;
      const inner: Record<string, string> = {};
      for (const [key, version] of Object.entries(v as Record<string, unknown>)) {
        if (typeof version === "string") inner[key] = version;
      }
      nextPicks[k] = inner;
    }
    versionPicks.value = nextPicks;
  }

  function saveLocal() {
    const key = storageKey();
    if (!key) return;
    writeJson(key, {
      pinned: pinned.value,
      turn: turnItems.value,
      session: sessionPins.value,
      only: onlySelectedBySlot.value,
      includes: defaultIncludes.value,
      picks: versionPicks.value,
    });
  }

  /** 代次变化或退出：清空全部本机状态与项目数据，旧代次内容不得继续展示。 */
  function resetLocal() {
    workspaceEpoch += 1;
    edits.clear();
    confirmedSources = [];
    persistChain = Promise.resolve();
    localLoadedFor = "";
    loadedStamp = "";
    clearSelectionState();
    dataSeq += 1;
    dataLoading = null;
    dataProjectId.value = null;
    sessions.value = [];
    sources.value = [];
    sourcesRevision.value = 0;
    sourcesReady.value = false;
    dataError.value = "";
    sourcesError.value = "";
    refreshRequired.value = false;
  }

  // 由 store 监听，离开会话页后也能立即作废所有旧请求。
  watch(workspaceStamp, resetLocal, { flush: "sync" });

  function newSlotToken(projectId: number): string {
    const existing = newSlots.get(projectId);
    if (existing) return existing;
    const token = newToken();
    newSlots.set(projectId, token);
    return token;
  }

  function slotKey(projectId: number, conversationId: number | null): string {
    loadLocal();
    const suffix = conversationId !== null ? `c${conversationId}` : `n${newSlotToken(projectId)}`;
    return `${workspaceStamp()}:${projectId}:${suffix}`;
  }

  function isLiveSlot(key: string): boolean {
    if (!isOwnedSlot(key)) return false;
    const match = /^([^:]*):([^:]*):([^:]*):n(.+)$/.exec(key);
    if (!match) return true;
    return newSlots.get(Number(match[3])) === match[4];
  }

  function dropSlot(key: string) {
    if (!key) return;
    const nextTurn = { ...turnItems.value };
    const nextSession = { ...sessionPins.value };
    const nextOnly = { ...onlySelectedBySlot.value };
    const nextIncludes = { ...defaultIncludes.value };
    const nextPicks = { ...versionPicks.value };
    const nextDrafts = { ...drafts.value };
    delete nextTurn[key];
    delete nextSession[key];
    delete nextOnly[key];
    for (const source of nextIncludes[key] ?? []) inclusionTokens.delete(`${key}:${source}`);
    delete nextIncludes[key];
    delete nextPicks[key];
    delete nextDrafts[key];
    draftEdits.delete(key);
    turnItems.value = nextTurn;
    sessionPins.value = nextSession;
    onlySelectedBySlot.value = nextOnly;
    defaultIncludes.value = nextIncludes;
    versionPicks.value = nextPicks;
    drafts.value = nextDrafts;
  }

  /** 返回项目首页时保留未完成的创建和草稿，否则为新会话更换临时槽令牌。 */
  function beginNewConversation(projectId: number | null): string {
    loadLocal();
    if (projectId === null) return "";
    const token = newSlots.get(projectId);
    let dropped = "";
    if (token) {
      dropped = `${workspaceStamp()}:${projectId}:n${token}`;
      // 正在创建、创建结果未知或仍有草稿时，返回项目首页应恢复原临时槽。
      if (pendingCreates.has(dropped) || drafts.value[dropped]) return "";
      dropSlot(dropped);
    }
    newSlots.set(projectId, newToken());
    slotEpoch.value += 1;
    saveLocal();
    return dropped;
  }

  function draftEdit(key: string): number {
    return draftEdits.get(key) ?? 0;
  }

  function draftFor(key: string): string {
    if (!isLiveSlot(key)) return "";
    return drafts.value[key] ?? "";
  }

  function setDraftFor(key: string, text: string): void {
    if (!isLiveSlot(key) || (drafts.value[key] ?? "") === text) return;
    draftEdits.set(key, ++editSequence);
    drafts.value = { ...drafts.value, [key]: text };
  }

  /* ---------------- 项目 ---------------- */

  async function loadProjects(force = false): Promise<void> {
    if (loading.value) return;
    if (loaded.value && !force) return;
    loading.value = true;
    error.value = "";
    try {
      projects.value = await listProjects();
      loaded.value = true;
    } catch (err) {
      // 旧后端 / 离线：保持空列表，界面走兼容回退
      error.value = messageOf(err, "项目列表暂不可用");
    } finally {
      loading.value = false;
    }
  }

  async function createProject(name: string, description = ""): Promise<Project | null> {
    const trimmed = name.trim();
    if (!trimmed || creating.value) return null;
    creating.value = true;
    error.value = "";
    try {
      const project = await apiCreateProject(trimmed, description.trim());
      if (!projects.value.some((p) => p.id === project.id)) projects.value = [...projects.value, project];
      return project;
    } catch (err) {
      error.value = messageOf(err, "新建项目失败");
      return null;
    } finally {
      creating.value = false;
    }
  }

  function isLegacy(conv: Conversation): boolean {
    return conv.context_mode !== "per_turn";
  }

  /** 当前已加载项目的会话：per_turn 归「会话」，其余归「历史分组」。 */
  const projectSessions = computed(() =>
    sessions.value
      .filter((c) => !isLegacy(c))
      .map((c) => ({ ...c, projectId: c.project_id ?? dataProjectId.value ?? 0 })),
  );
  const legacySessions = computed(() =>
    sessions.value
      .filter((c) => isLegacy(c))
      .map((c) => ({ ...c, projectId: c.project_id ?? dataProjectId.value ?? 0 })),
  );
  const pinnedSessions = computed(() => {
    const byId = new Map(sessions.value.map((c) => [c.id, c]));
    return pinned.value
      .filter((p) => p.projectId === dataProjectId.value)
      .map((p) => {
        const conv = byId.get(p.id);
        return conv ? { ...conv, projectId: p.projectId } : null;
      })
      .filter((c): c is Conversation & { projectId: number } => c !== null);
  });

  /* ---------------- 候选缓存 ---------------- */

  function optionCacheKey(projectId: number, option: { kind: string; source_id: string; version: string }): string {
    return `${workspaceStamp()}:${projectId}:${option.kind}:${option.source_id}:${option.version}`;
  }

  function latestOptionKey(projectId: number, option: { kind: string; source_id: string }): string {
    return `${workspaceStamp()}:${projectId}:${option.kind}:${option.source_id}`;
  }

  function rememberOptions(projectId: number, options: ContextOption[]) {
    if (!options.length || !Number.isInteger(projectId) || projectId <= 0) return;
    const next = { ...optionCache.value };
    const latest = { ...latestOptions.value };
    for (const option of options) {
      next[optionCacheKey(projectId, option)] = option;
      latest[latestOptionKey(projectId, option)] = option;
    }
    optionCache.value = next;
    latestOptions.value = latest;
  }

  /** 标题与归属展示：优先同版本候选，其次同来源最近一次候选；版本始终以调用方为准。 */
  function cachedOption(
    projectId: number,
    source: { kind: string; source_id: string; version: string },
  ): ContextOption | null {
    const exact = optionCache.value[optionCacheKey(projectId, source)];
    if (exact) return exact;
    const latest = latestOptions.value[latestOptionKey(projectId, source)];
    return latest ? { ...latest, version: source.version } : null;
  }

  /* ---------------- 项目数据 ---------------- */

  function applyEdit(list: ProjectSource[], edit: { key: string; item?: ProjectSource }) {
    const next = list.filter((s) => contextKey(s) !== edit.key);
    if (edit.item) next.push(edit.item);
    return next;
  }

  function validRevision(value: number) {
    return Number.isInteger(value) && value >= 1 && value <= 2 ** 31 - 1;
  }

  function acceptSources(result: ProjectSourcesResult) {
    if (!validRevision(result.revision) || result.project_id !== dataProjectId.value) {
      sourcesReady.value = false;
      throw new Error("项目资料清单或版本无效");
    }
    confirmedSources = result.items;
    sourcesRevision.value = result.revision;
    sourcesReady.value = true;
    let visible = confirmedSources;
    for (const edit of edits) visible = applyEdit(visible, edit);
    sources.value = visible;
  }

  async function reloadSources(projectId: number): Promise<ProjectSourcesResult> {
    const current = refreshOwner(projectId);
    try {
      const res = await getProjectSources(projectId);
      if (current()) acceptSources(res);
      return res;
    } catch (err) {
      if (current()) sourcesReady.value = false;
      throw err;
    }
  }

  async function fetchProjectData(projectId: number, seq: number): Promise<void> {
    dataError.value = "";
    try {
      const [convs, src] = await Promise.all([
        listProjectConversations(projectId),
        getProjectSources(projectId),
      ]);
      if (seq !== dataSeq) return;
      sessions.value = convs;
      acceptSources(src);
      // 补标题：后端 sources 不带标题，取一页候选做缓存（失败不阻塞）
      if (src.items.some((s) => !s.title)) {
        const options = await listContextOptions(projectId, { limit: 100 });
        if (seq !== dataSeq) return;
        rememberOptions(projectId, options.items);
      }
    } catch (err) {
      if (seq !== dataSeq) return;
      sessions.value = [];
      sources.value = [];
      sourcesRevision.value = 0;
      sourcesReady.value = false;
      dataError.value = messageOf(err, "项目会话暂不可用");
    }
  }

  async function loadProjectData(projectId: number): Promise<void> {
    loadLocal();
    if (dataLoading && dataLoading.projectId === projectId) return dataLoading.promise;
    const seq = ++dataSeq;
    edits.clear();
    // 换项目才是全新上下文：旧项目的「待确认刷新」随之作废；同一项目的重新载入不清除。
    if (dataProjectId.value !== projectId) {
      refreshRequired.value = false;
      confirmedSources = [];
      // 新项目读取期间不能把上一项目的清单和 revision 当作当前项目的发送依据。
      sourcesReady.value = false;
      sourcesRevision.value = 0;
      sources.value = [];
      sessions.value = [];
    }
    dataProjectId.value = projectId;
    const promise = fetchProjectData(projectId, seq).finally(() => {
      if (dataLoading?.seq === seq) dataLoading = null;
    });
    dataLoading = { projectId, seq, promise };
    return promise;
  }

  async function createSession(projectId: number, input: { title?: string } = {}): Promise<Conversation> {
    const conv = await createProjectConversation(projectId, input);
    noteSessionCreated(projectId, conv);
    return conv;
  }

  /** 新建会话后同步到左栏列表（仅当前项目）。 */
  function noteSessionCreated(projectId: number, conv: Conversation): void {
    if (dataProjectId.value !== projectId) return;
    if (sessions.value.some((c) => c.id === conv.id)) return;
    sessions.value = [conv, ...sessions.value];
  }

  /* ---------------- 置顶 ---------------- */
  function isPinned(id: number): boolean {
    return pinned.value.some((p) => p.id === id);
  }

  function togglePin(id: number, projectId: number) {
    loadLocal();
    if (isPinned(id)) pinned.value = pinned.value.filter((p) => p.id !== id);
    else pinned.value = [{ id, projectId }, ...pinned.value];
    saveLocal();
  }

  /* ---------------- 三态资料选择 ---------------- */

  function ownerLabel(): string {
    return projectById(dataProjectId.value)?.name || "当前项目";
  }

  function toItem(option: ContextOption, state: ContextState): ContextItem {
    return {
      kind: option.kind,
      source_id: option.source_id,
      version: option.version,
      title: option.title,
      owner: option.owner || ownerLabel(),
      preview: option.preview,
      state,
      mode: state === "session" ? "fixed" : "default",
    };
  }

  /** 项目默认只在当前已加载项目的成功读取结果内共享。 */
  function projectItems(projectId: number): ContextItem[] {
    if (dataProjectId.value !== projectId || !sourcesReady.value) return [];
    return sources.value.map((s) => {
      const cached = cachedOption(projectId, s);
      return {
        kind: s.kind,
        source_id: s.source_id,
        version: s.version,
        title: s.title || cached?.title || "已选资料",
        owner: cached?.owner || ownerLabel(),
        preview: cached?.preview || "",
        state: "project" as const,
        mode: s.mode,
      };
    });
  }

  /**
   * 合并三态：同一资料只出现一次。
   * 版本以用户明确选定的为准；未选定时同版本沿用既有优先级（项目默认 > 会话固定 > 本轮），
   * 不同版本则 会话固定 > 本轮 > 项目默认，本地显式选择不被项目默认覆盖；
   * 不同版本并存由 versionConflicts 要求用户明确选择。
   */
  function itemsFor(projectId: number | null, conversationId: number | null): ContextItem[] {
    if (projectId === null) return [];
    loadLocal();
    const slot = slotKey(projectId, conversationId);
    const picks = versionPicks.value[slot] ?? {};
    const only = onlySelectedBySlot.value[slot] === true;
    const included = new Set(defaultIncludes.value[slot] ?? []);
    const merged = new Map<string, ContextItem>();
    const consider = (item: ContextItem) => {
      const key = contextKey(item);
      const current = merged.get(key);
      if (!current) {
        merged.set(key, item);
        return;
      }
      // 未加入本轮的项目默认可以单独展示，但不得遮住本轮或固定项。
      if (item.state === "project" && only && !included.has(key)) return;
      const picked = picks[key];
      if (picked) {
        if (current.version !== picked && item.version === picked) merged.set(key, item);
        return;
      }
      // 同版本并存：沿用既有合并优先级（项目默认 > 会话固定 > 本轮），不改变已有展示与提交 mode
      if (current.version === item.version) {
        merged.set(key, item);
        return;
      }
      // 版本不同：本地显式选择（会话固定 > 本轮）不被项目默认静默覆盖
      if (STATE_RANK[item.state] > STATE_RANK[current.state]) merged.set(key, item);
    };
    for (const item of turnItems.value[slot] ?? []) consider(item);
    for (const item of sessionPins.value[slot] ?? []) consider(item);
    for (const item of projectItems(projectId)) consider(item);
    return Array.from(merged.values());
  }

  /**
   * 本轮最终清单里同一来源存在多个版本、且用户尚未明确选择：发送前必须解决（§3.1）。
   * 只看本轮实际会用到的候选（开启「仅用所选资料」时未加入本轮的项目默认项不算）。
   */
  function versionConflicts(projectId: number | null, conversationId: number | null): VersionConflict[] {
    if (projectId === null) return [];
    loadLocal();
    const slot = slotKey(projectId, conversationId);
    const picks = versionPicks.value[slot] ?? {};
    const only = onlySelectedBySlot.value[slot] === true;
    const included = new Set(defaultIncludes.value[slot] ?? []);
    const byKey = new Map<string, ContextItem[]>();
    const add = (item: ContextItem) => {
      const key = contextKey(item);
      if (item.state === "project" && only && !included.has(key)) return;
      const list = byKey.get(key);
      if (list) list.push(item);
      else byKey.set(key, [item]);
    };
    for (const item of turnItems.value[slot] ?? []) add(item);
    for (const item of sessionPins.value[slot] ?? []) add(item);
    for (const item of projectItems(projectId)) add(item);
    const conflicts: VersionConflict[] = [];
    for (const [key, list] of byKey) {
      if (new Set(list.map((item) => item.version)).size < 2) continue;
      if (list.some((item) => item.version === picks[key])) continue;
      const top = list.reduce((a, b) => (STATE_RANK[b.state] > STATE_RANK[a.state] ? b : a));
      conflicts.push({
        key,
        title: top.title,
        candidates: list.map((item) => ({ version: item.version, state: item.state, mode: contextModeOf(item) })),
      });
    }
    return conflicts;
  }

  /** 用户明确选定某来源在本槽使用的版本。 */
  function setVersionPick(projectId: number, conversationId: number | null, key: string, version: string) {
    loadLocal();
    const slot = slotKey(projectId, conversationId);
    versionPicks.value = { ...versionPicks.value, [slot]: { ...(versionPicks.value[slot] ?? {}), [key]: version } };
    saveLocal();
  }

  function onlySelected(projectId: number | null, conversationId: number | null = null): boolean {
    if (projectId === null) return false;
    loadLocal();
    return onlySelectedBySlot.value[slotKey(projectId, conversationId)] === true;
  }

  function setOnlySelected(projectId: number, value: boolean, conversationId: number | null = null) {
    loadLocal();
    const slot = slotKey(projectId, conversationId);
    const next = { ...onlySelectedBySlot.value };
    if (value) next[slot] = true;
    else delete next[slot];
    onlySelectedBySlot.value = next;
    saveLocal();
  }

  function isDefaultIncluded(projectId: number, conversationId: number | null, key: string): boolean {
    loadLocal();
    return (defaultIncludes.value[slotKey(projectId, conversationId)] ?? []).includes(key);
  }

  /** 开启「仅用所选资料」时，把项目默认项显式加入本轮（项目默认本身保持挂载）。 */
  function setDefaultIncluded(projectId: number, conversationId: number | null, key: string, value: boolean) {
    loadLocal();
    const slot = slotKey(projectId, conversationId);
    const current = defaultIncludes.value[slot] ?? [];
    if (value && !current.includes(key)) inclusionTokens.set(`${slot}:${key}`, ++editSequence);
    if (!value) inclusionTokens.delete(`${slot}:${key}`);
    const next = value ? Array.from(new Set([...current, key])) : current.filter((k) => k !== key);
    defaultIncludes.value = { ...defaultIncludes.value, [slot]: next };
    saveLocal();
  }

  /**
   * 本轮最终清单：仅用所选关闭时合并项目默认、本轮与会话固定；
   * 开启时只用本轮与会话固定，项目默认须由用户显式加入。
   */
  function finalItems(projectId: number, conversationId: number | null): ContextItem[] {
    const only = onlySelected(projectId, conversationId);
    const included = new Set(defaultIncludes.value[slotKey(projectId, conversationId)] ?? []);
    return itemsFor(projectId, conversationId).filter(
      (item) => item.state !== "project" || !only || included.has(contextKey(item)),
    );
  }

  /** 同时记录发送时使用的「加入本轮」标记，避免响应到达时误清新加的标记。 */
  function turnSelection(projectId: number, conversationId: number | null): TurnSelection {
    const items = finalItems(projectId, conversationId);
    const slot = slotKey(projectId, conversationId);
    const includes = new Set(defaultIncludes.value[slot] ?? []);
    return {
      origins: items.map((item) => ({ ...item })),
      sources: items.map((item) => ({
        kind: item.kind,
        source_id: item.source_id,
        version: item.version,
        mode: contextModeOf(item),
      })),
      includedDefaults: items.filter((item) => item.state === "project" && includes.has(contextKey(item)))
        .map((item) => {
          const key = contextKey(item);
          return { key, token: inclusionTokens.get(`${slot}:${key}`) ?? 0 };
        }),
    };
  }

  /** 提交给 /turns 的来源清单：只含最终清单，不带 only_selected。 */
  function turnSources(projectId: number, conversationId: number | null): TurnSourceInput[] {
    return turnSelection(projectId, conversationId).sources;
  }

  function stateOf(
    projectId: number | null,
    conversationId: number | null,
    key: string,
  ): ContextState | null {
    return itemsFor(projectId, conversationId).find((i) => contextKey(i) === key)?.state ?? null;
  }

  /** 只在当前槽内移除；项目默认项（当前项目共享）按既有语义一并移除。 */
  function dropInSlot(projectId: number, slot: string, key: string): { wasProject: boolean } {
    const ownsProject = dataProjectId.value === projectId;
    const before = sources.value.length;
    if (ownsProject) sources.value = sources.value.filter((s) => contextKey(s) !== key);
    const turn = (turnItems.value[slot] ?? []).filter((i) => contextKey(i) !== key);
    const session = (sessionPins.value[slot] ?? []).filter((i) => contextKey(i) !== key);
    const includes = (defaultIncludes.value[slot] ?? []).filter((k) => k !== key);
    inclusionTokens.delete(`${slot}:${key}`);
    const picks = { ...(versionPicks.value[slot] ?? {}) };
    delete picks[key];
    turnItems.value = { ...turnItems.value, [slot]: turn };
    sessionPins.value = { ...sessionPins.value, [slot]: session };
    defaultIncludes.value = { ...defaultIncludes.value, [slot]: includes };
    versionPicks.value = { ...versionPicks.value, [slot]: picks };
    return { wasProject: ownsProject && sources.value.length !== before };
  }

  /** 确认刷新与常规编辑共用一条写队列，每次 PUT 以最近成功的完整清单为准。 */
  function persistDefaults(key: string): Promise<void> {
    const projectId = dataProjectId.value;
    if (projectId === null) return persistChain;
    if (!sourcesReady.value) {
      sourcesError.value = "项目资料尚未载入，未保存项目默认资料";
      return persistChain;
    }
    const current = refreshOwner(projectId);
    const edit = { key, item: sources.value.find((s) => contextKey(s) === key) };
    edits.add(edit);
    persistChain = persistChain.then(async () => {
      if (!current() || !sourcesReady.value) {
        edits.delete(edit);
        return;
      }
      try {
        const res = await replaceProjectSources(projectId, {
          expected_revision: sourcesRevision.value,
          sources: applyEdit(confirmedSources, edit),
        });
        edits.delete(edit);
        if (!current()) return;
        acceptSources(res);
        sourcesError.value = "";
      } catch (err) {
        edits.delete(edit);
        if (!current()) return;
        const conflict = err instanceof ApiError && err.code === "REVISION_CONFLICT";
        const gone = err instanceof ApiError && err.status === 404;
        try {
          await reloadSources(projectId);
        } catch {
          // 回读失败：没有可信 revision，禁止发送直到重新载入
          if (current()) sourcesReady.value = false;
        }
        if (!current()) return;
        sourcesError.value = conflict
          ? "项目资料已被其他窗口修改，已刷新为最新状态"
          : gone
            ? "部分资料已不可用，已刷新为最新状态"
            : messageOf(err, "项目默认资料保存失败，已恢复为服务器状态");
      }
    });
    return persistChain;
  }

  /** 选中/取消一个候选；已选则移除，未选则按 state 加入。 */
  async function toggleOption(
    projectId: number,
    conversationId: number | null,
    option: ContextOption,
    state: ContextState = "turn",
  ): Promise<void> {
    loadLocal();
    const key = contextKey(option);
    rememberOptions(projectId, [option]);
    const existing = stateOf(projectId, conversationId, key);
    if (existing) {
      await removeItem(projectId, conversationId, key);
      return;
    }
    await setItemState(projectId, conversationId, option, state);
  }

  async function setItemState(
    projectId: number,
    conversationId: number | null,
    option: ContextOption,
    state: ContextState,
  ): Promise<void> {
    loadLocal();
    const key = contextKey(option);
    const slot = slotKey(projectId, conversationId);
    rememberOptions(projectId, [option]);
    const { wasProject } = dropInSlot(projectId, slot, key);
    const item = toItem(option, state);
    if (state === "turn") {
      turnItems.value = { ...turnItems.value, [slot]: [...(turnItems.value[slot] ?? []), item] };
    } else if (state === "session") {
      sessionPins.value = { ...sessionPins.value, [slot]: [...(sessionPins.value[slot] ?? []), item] };
    } else if (dataProjectId.value === projectId && sourcesReady.value) {
      sources.value = [
        ...sources.value.filter((s) => contextKey(s) !== key),
        { kind: option.kind, source_id: option.source_id, version: option.version, mode: "default", title: option.title },
      ];
    } else {
      sourcesError.value = "项目资料尚未载入，未保存项目默认资料";
      saveLocal();
      return;
    }
    saveLocal();
    if (wasProject || state === "project") await persistDefaults(key);
  }

  async function removeItem(
    projectId: number,
    conversationId: number | null,
    key: string,
  ): Promise<void> {
    loadLocal();
    const wasProject =
      dataProjectId.value === projectId && sources.value.some((s) => contextKey(s) === key);
    dropInSlot(projectId, slotKey(projectId, conversationId), key);
    saveLocal();
    if (wasProject) await persistDefaults(key);
  }

  /** 清空某个槽的本轮选择（会话固定与项目默认保留）。 */
  function clearTurn(projectId: number, conversationId: number | null) {
    loadLocal();
    const slot = slotKey(projectId, conversationId);
    if (!turnItems.value[slot]?.length) return;
    turnItems.value = { ...turnItems.value, [slot]: [] };
    saveLocal();
  }

  /** 显式选版只对仍然存在的候选有效：候选都不在了就清掉，避免用过期选择静默替换新版本。 */
  function prunePicks(slot: string): boolean {
    const picks = versionPicks.value[slot];
    if (!picks || !Object.keys(picks).length) return false;
    const versions = new Map<string, Set<string>>();
    const add = (item: { kind: string; source_id: string; version: string }) => {
      const key = contextKey(item);
      const set = versions.get(key);
      if (set) set.add(item.version);
      else versions.set(key, new Set([item.version]));
    };
    for (const item of turnItems.value[slot] ?? []) add(item);
    for (const item of sessionPins.value[slot] ?? []) add(item);
    if (dataProjectId.value !== null) for (const item of projectItems(dataProjectId.value)) add(item);
    const next: Record<string, string> = {};
    let changed = false;
    for (const [key, version] of Object.entries(picks)) {
      if (versions.get(key)?.has(version)) next[key] = version;
      else changed = true;
    }
    if (changed) versionPicks.value = { ...versionPicks.value, [slot]: next };
    return changed;
  }

  /** 成功后只移除本次已提交的本轮选择；发送期间新加的选择保留。 */
  function clearSubmittedTurn(
    projectId: number,
    conversationId: number | null,
    submitted: TurnSourceInput[],
    includedDefaults?: TurnSelection["includedDefaults"],
  ): void {
    loadLocal();
    const slot = slotKey(projectId, conversationId);
    const done = new Set(submitted.map((s) => `${s.kind}:${s.source_id}:${s.version}:${s.mode}`));
    const list = turnItems.value[slot] ?? [];
    const next = list.filter(
      (item) => !done.has(`${item.kind}:${item.source_id}:${item.version}:${contextModeOf(item)}`),
    );
    // 「加入本轮」是一次性标记：本次以项目默认身份提交过的项，成功后不再自动带入下一轮
    const submittedAsProject = new Set(
      includedDefaults
        ? includedDefaults
            .filter(({ key, token }) => (inclusionTokens.get(`${slot}:${key}`) ?? 0) === token)
            .map(({ key }) => key)
        : submitted.map(contextKey),
    );
    const includes = defaultIncludes.value[slot] ?? [];
    for (const key of submittedAsProject) inclusionTokens.delete(`${slot}:${key}`);
    const nextIncludes = includes.filter((key) => !submittedAsProject.has(key));
    if (next.length !== list.length) turnItems.value = { ...turnItems.value, [slot]: next };
    if (nextIncludes.length !== includes.length) defaultIncludes.value = { ...defaultIncludes.value, [slot]: nextIncludes };
    if (prunePicks(slot) || next.length !== list.length || nextIncludes.length !== includes.length) saveLocal();
  }

  /**
   * 新会话拿到 id 后，把本轮选择、会话固定、仅用所选、加入标记与草稿从临时槽迁到真实会话。
   * fromSlot：指定来源槽（发送前置阶段用户已切走时用），缺省取当前临时槽；两者相同时才作废当前令牌。
   */
  function adoptNewSessionPins(projectId: number, conversationId: number, fromSlot?: string) {
    loadLocal();
    const current = slotKey(projectId, null);
    const from = fromSlot ?? current;
    const to = slotKey(projectId, conversationId);
    if (current === from) newSlots.delete(projectId);
    if (from === to) return;
    const merge = (a: ContextItem[], b: ContextItem[]) => {
      const merged = new Map<string, ContextItem>();
      for (const item of [...a, ...b]) merged.set(contextKey(item), item);
      return Array.from(merged.values());
    };
    turnItems.value = { ...turnItems.value, [to]: merge(turnItems.value[to] ?? [], turnItems.value[from] ?? []) };
    sessionPins.value = { ...sessionPins.value, [to]: merge(sessionPins.value[to] ?? [], sessionPins.value[from] ?? []) };
    onlySelectedBySlot.value = {
      ...onlySelectedBySlot.value,
      ...(onlySelectedBySlot.value[from] ? { [to]: true } : {}),
    };
    defaultIncludes.value = {
      ...defaultIncludes.value,
      [to]: Array.from(new Set([...(defaultIncludes.value[to] ?? []), ...(defaultIncludes.value[from] ?? [])])),
    };
    versionPicks.value = {
      ...versionPicks.value,
      [to]: { ...(versionPicks.value[from] ?? {}), ...(versionPicks.value[to] ?? {}) },
    };
    if (drafts.value[from] !== undefined && drafts.value[to] === undefined) {
      drafts.value = { ...drafts.value, [to]: drafts.value[from] };
    }
    dropSlot(from);
    slotEpoch.value += 1;
    saveLocal();
  }

  /* ---------------- 逐轮发送前置 ---------------- */

  /** 等待项目默认写入完成（含失败后的回读）。 */
  function sourcesSettled(): Promise<void> {
    return persistChain;
  }

  /** 同一项目 ID 在切换工作区或重新载入后也可能重现。 */
  function refreshOwner(projectId: number) {
    const seq = dataSeq;
    const stamp = workspaceIdentity();
    return () => seq === dataSeq && dataProjectId.value === projectId && workspaceIdentity() === stamp;
  }

  /** 取得可用于发送的项目 revision；来源清单降级或 revision 不可信时抛出，由调用方拒绝发送。 */
  async function readyRevision(projectId: number): Promise<number> {
    loadLocal();
    await persistChain;
    // 标记属于上一个项目上下文时先切到本项目（换项目会作废旧标记），再判定
    if (dataProjectId.value !== projectId) await loadProjectData(projectId);
    if (refreshRequired.value) {
      // 版本已变化或刷新失败：只能由用户确认刷新结果后解除，禁止自动重试发送。
      throw new Error("项目资料版本已变化，请先确认刷新结果后再发送");
    }
    if (!sourcesReady.value) await loadProjectData(projectId);
    if (dataProjectId.value !== projectId || !sourcesReady.value || !validRevision(sourcesRevision.value)) {
      throw new Error(dataError.value || "项目资料清单暂不可用");
    }
    return sourcesRevision.value;
  }

  /**
   * REVISION_CONFLICT / SOURCE_UNAVAILABLE 后的刷新（§7.3）：重新读取项目来源与当前授权候选。
   * 只返回刷新结果，由用户逐项确认；这里不改任何选择、不替换版本、不回退全库检索。
   * 刷新失败时置 refreshRequired，发送保持禁止，直到用户完成一次成功确认。
   */
  async function refreshForTurn(
    projectId: number,
    lookups: { kind: ProjectSourceKind; source_id: string; title: string }[] = [],
  ): Promise<{ revision: number; options: ContextOption[]; degraded: boolean; message: string }> {
    loadLocal();
    const current = refreshOwner(projectId);
    await persistChain;
    if (!current()) throw new Error("项目已切换，刷新结果已丢弃");
    refreshRequired.value = true;
    // 每页 100，最多 20 页；超出即视为无法完整核对，刷新失败而不是误判「已撤回」
    const MAX_PAGES = 20;
    try {
      const res = await reloadSources(projectId);
      if (!current()) throw new Error("项目已切换，刷新结果已丢弃");
      const options: ContextOption[] = [];
      const seen = new Set<string>();
      const page = async (query: { q?: string; kinds: readonly ProjectSourceKind[]; cursor: string | null }) => {
        const result = await listContextOptions(projectId, { ...query, limit: 100 });
        // 项目已切换：刷新结果作废
        if (!current()) throw new Error("项目已切换，刷新结果已丢弃");
        // 候选降级：无法确认当前授权候选，刷新失败；不得把「查不到」当成「已撤回」
        if (result.degraded) throw new Error(result.message || "资料候选暂不可用");
        for (const option of result.items) {
          const key = contextKey(option);
          if (seen.has(key)) continue;
          seen.add(key);
          options.push(option);
        }
        return result.nextCursor;
      };
      // §7.3 步骤 2：按 kinds + 分页取全量当前授权候选；取全后仍不存在的来源才是已撤回/删除/不可访问
      let cursor: string | null = null;
      for (let index = 0; index < MAX_PAGES; index += 1) {
        cursor = await page({ kinds: PROJECT_SOURCE_KINDS, cursor });
        if (!cursor) break;
      }
      if (cursor) {
        // 全量分页超限：逐项按标题搜索补查（同样分页，且只认 (kind, source_id) 精确命中，不按标题相似替换）。
        // 任何一项仍无法确认（没有标题、搜索分页也超限或搜不到）都让刷新失败：
        // 分不清「未找到」与「已撤回」时不得给「只能移除」；发送保持禁止，由用户重试刷新。
        for (const lookup of lookups) {
          const key = `${lookup.kind}:${lookup.source_id}`;
          if (seen.has(key)) continue;
          if (!lookup.title) throw new Error("资料候选过多，无法完整核对");
          let next: string | null = null;
          for (let index = 0; index < MAX_PAGES && !seen.has(key); index += 1) {
            next = await page({ q: lookup.title, kinds: [lookup.kind], cursor: next });
            if (!next) break;
          }
          if (!seen.has(key)) throw new Error("资料候选过多，无法完整核对");
        }
      }
      if (!current()) throw new Error("项目已切换，刷新结果已丢弃");
      rememberOptions(projectId, options);
      return { revision: res.revision, options, degraded: false, message: "" };
    } catch (err) {
      if (current()) sourcesReady.value = false;
      throw err instanceof Error ? err : new Error("资料刷新失败");
    }
  }

  /**
   * 用户确认后的版本刷新：项目默认项以完整清单和最新 revision 显式 PUT，
   * 本轮与会话固定只在当前槽内更新或移除。已隐藏或不可访问的选择不会自动恢复。
   */
  async function applyTurnRefresh(
    projectId: number,
    conversationId: number | null,
    plan: TurnRefreshPlan,
  ): Promise<{ revision: number }> {
    loadLocal();
    const current = refreshOwner(projectId);
    const slot = slotKey(projectId, conversationId);
    const origins = new Map(plan.origins.map((item) => [contextKey(item), item]));
    const updates = new Map(plan.updates.map((u) => [u.key, u]));
    const removes = new Set(plan.removes);
    const isDefault = (key: string) => origins.get(key)?.state === "project";
    const patch = (list: ContextItem[]) => list.flatMap((item) => {
      const key = contextKey(item);
      const origin = origins.get(key);
      if (origin?.state !== item.state || origin.version !== item.version) return [item];
      if (removes.has(key)) return [];
      const update = updates.get(key);
      return update ? [{ ...item, version: update.version, title: update.title || item.title }] : [item];
    });

    // 同步入队，等前一笔写入完成后再组装全量 PUT。后续编辑也会基于这次的回执。
    const run = persistChain.then(async () => {
      if (!current() || !sourcesReady.value) throw new Error("项目资料清单暂不可用");
      const nextSources = confirmedSources.filter((s) => {
        const key = contextKey(s);
        return !isDefault(key) || !removes.has(key) || origins.get(key)?.version !== s.version;
      });
      let changed = nextSources.length !== confirmedSources.length;
      for (const update of plan.updates) {
        if (!isDefault(update.key)) continue;
        const index = nextSources.findIndex((s) => contextKey(s) === update.key);
        const previous = nextSources[index];
        if (previous?.version === update.version) continue;
        if (previous && origins.get(update.key)?.version !== previous.version) {
          throw new Error("项目资料版本已变化，请重新刷新");
        }
        const item: ProjectSource = {
          kind: update.kind,
          source_id: update.source_id,
          version: update.version,
          mode: previous?.mode ?? "default",
          title: update.title || previous?.title,
        };
        if (previous) nextSources[index] = item;
        else nextSources.push(item);
        changed = true;
      }
      if (changed) {
        const res = await replaceProjectSources(projectId, {
          expected_revision: sourcesRevision.value,
          sources: nextSources,
        });
        if (!current()) throw new Error("项目已切换，刷新结果已丢弃");
        acceptSources(res);
        sourcesError.value = "";
      }
      turnItems.value = { ...turnItems.value, [slot]: patch(turnItems.value[slot] ?? []) };
      sessionPins.value = { ...sessionPins.value, [slot]: patch(sessionPins.value[slot] ?? []) };
      defaultIncludes.value = {
        ...defaultIncludes.value,
        [slot]: (defaultIncludes.value[slot] ?? []).filter((key) => !isDefault(key) || !removes.has(key)),
      };
      // 同源多版本时，显式选择跟随这次确认，其他状态的版本和后续选择不变。
      const picks = { ...(versionPicks.value[slot] ?? {}) };
      for (const [key, origin] of origins) {
        if (picks[key] !== origin.version) continue;
        if (removes.has(key)) delete picks[key];
        const update = updates.get(key);
        if (update) picks[key] = update.version;
      }
      versionPicks.value = { ...versionPicks.value, [slot]: picks };
      prunePicks(slot);
      saveLocal();
      refreshRequired.value = false;
      return { revision: sourcesRevision.value };
    });
    persistChain = run.then(() => undefined, () => undefined);
    return run;
  }

  return {
    projects,
    loading,
    loaded,
    error,
    creating,
    dataProjectId,
    sessions,
    sources,
    sourcesRevision,
    sourcesReady,
    refreshRequired,
    dataError,
    sourcesError,
    pinned,
    turnItems,
    sessionPins,
    onlySelectedBySlot,
    defaultIncludes,
    versionPicks,
    optionCache,
    slotEpoch,
    defaultProject,
    projectSessions,
    legacySessions,
    pinnedSessions,
    projectById,
    isLegacy,
    loadLocal,
    saveLocal,
    resetLocal,
    workspaceStamp,
    workspaceIdentity,
    pendingTurns,
    pendingCreates,
    draftEdit,
    slotKey,
    beginNewConversation,
    draftFor,
    setDraftFor,
    loadProjects,
    createProject,
    loadProjectData,
    reloadSources,
    createSession,
    noteSessionCreated,
    isPinned,
    togglePin,
    rememberOptions,
    itemsFor,
    finalItems,
    turnSelection,
    turnSources,
    versionConflicts,
    setVersionPick,
    stateOf,
    onlySelected,
    setOnlySelected,
    isDefaultIncluded,
    setDefaultIncluded,
    toggleOption,
    setItemState,
    removeItem,
    clearTurn,
    clearSubmittedTurn,
    adoptNewSessionPins,
    sourcesSettled,
    readyRevision,
    refreshForTurn,
    applyTurnRefresh,
  };
});
