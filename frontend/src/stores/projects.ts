/**
 * F02-02 项目层状态：项目列表、当前项目会话（per_turn 与 legacy 历史分组）、置顶、
 * 以及 @ 选择的「三态」资料（本轮 / 会话固定 / 项目默认）与「仅用所选资料」。
 *
 * 边界：
 * - 项目默认写入后端（PUT /projects/{p}/sources，mode=default，带 expected_revision）。
 * - 本轮、会话固定、仅用所选资料只留在本机（按工作区+代次隔离），逐轮发送在后续阶段接入。
 * - 任何请求失败都不抛给界面：列表保持可用并给出 error 文案。
 */
import { computed, ref } from "vue";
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
  type ContextOption,
  type Project,
  type ProjectSource,
  type ProjectSourceKind,
} from "../api/projects";
import type { Conversation } from "../api/types";
import { useAuth } from "./auth";

export type ContextState = "turn" | "session" | "project";

export interface ContextItem {
  kind: ProjectSourceKind;
  source_id: string;
  version: string;
  title: string;
  owner: string;
  preview: string;
  state: ContextState;
}

export interface PinnedSession {
  id: number;
  projectId: number;
}

export const CONTEXT_STATE_LABELS: Record<ContextState, string> = {
  turn: "本轮",
  session: "会话固定",
  project: "项目默认",
};

export function contextKey(item: { kind: string; source_id: string }): string {
  return `${item.kind}:${item.source_id}`;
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
    (v.state === "turn" || v.state === "session" || v.state === "project")
  );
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
  const sourcesRevision = ref(1);
  const dataError = ref("");
  const sourcesError = ref("");
  let dataSeq = 0;

  const pinned = ref<PinnedSession[]>([]);
  const turnItems = ref<ContextItem[]>([]);
  const sessionPins = ref<Record<string, ContextItem[]>>({});
  const onlySelectedByProject = ref<Record<string, boolean>>({});
  /** 候选标题缓存：后端 sources 列表不带标题，用它补标签展示。 */
  const optionCache = ref<Record<string, ContextOption>>({});
  let persistChain: Promise<void> = Promise.resolve();
  let localLoadedFor = "";

  const defaultProject = computed<Project | null>(
    () => projects.value.find((p) => p.is_default) ?? projects.value[0] ?? null,
  );

  function projectById(id: number | null): Project | null {
    if (id === null) return null;
    return projects.value.find((p) => p.id === id) ?? null;
  }

  function storageKey(prefix: string): string {
    const auth = useAuth();
    if (!auth.workspaceId || !auth.generation) return "";
    return `folio.${prefix}.v1.${auth.workspaceId}.${auth.generation}`;
  }

  function loadLocal() {
    const key = storageKey("ctx");
    if (!key || key === localLoadedFor) return;
    localLoadedFor = key;
    const raw = readJson<Record<string, unknown>>(key, {});
    const pins = Array.isArray(raw.pinned) ? raw.pinned : [];
    pinned.value = pins
      .map((p) => ({ id: Number((p as PinnedSession)?.id), projectId: Number((p as PinnedSession)?.projectId) }))
      .filter((p) => Number.isInteger(p.id) && p.id > 0 && Number.isInteger(p.projectId) && p.projectId > 0);
    turnItems.value = Array.isArray(raw.turn) ? raw.turn.filter(isContextItem) : [];
    const sp = (raw.session && typeof raw.session === "object" ? raw.session : {}) as Record<string, unknown>;
    const nextSession: Record<string, ContextItem[]> = {};
    for (const [k, list] of Object.entries(sp)) {
      if (Array.isArray(list)) nextSession[k] = list.filter(isContextItem);
    }
    sessionPins.value = nextSession;
    const only = (raw.only && typeof raw.only === "object" ? raw.only : {}) as Record<string, unknown>;
    const nextOnly: Record<string, boolean> = {};
    for (const [k, v] of Object.entries(only)) if (v === true) nextOnly[k] = true;
    onlySelectedByProject.value = nextOnly;
  }

  function saveLocal() {
    const key = storageKey("ctx");
    if (!key) return;
    writeJson(key, {
      pinned: pinned.value,
      turn: turnItems.value,
      session: sessionPins.value,
      only: onlySelectedByProject.value,
    });
  }

  function resetLocal() {
    localLoadedFor = "";
    pinned.value = [];
    turnItems.value = [];
    sessionPins.value = {};
    onlySelectedByProject.value = {};
  }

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

  function rememberOptions(options: ContextOption[]) {
    if (!options.length) return;
    const next = { ...optionCache.value };
    for (const option of options) next[contextKey(option)] = option;
    optionCache.value = next;
  }

  async function reloadSources(projectId: number): Promise<void> {
    const res = await getProjectSources(projectId);
    sources.value = res.items;
    sourcesRevision.value = res.revision;
  }

  async function loadProjectData(projectId: number): Promise<void> {
    const seq = ++dataSeq;
    dataProjectId.value = projectId;
    dataError.value = "";
    try {
      const [convs, src] = await Promise.all([
        listProjectConversations(projectId),
        getProjectSources(projectId),
      ]);
      if (seq !== dataSeq) return;
      sessions.value = convs;
      sources.value = src.items;
      sourcesRevision.value = src.revision;
      // 补标题：后端 sources 不带标题，取一页候选做缓存（失败不阻塞）
      if (src.items.some((s) => !s.title)) {
        const options = await listContextOptions(projectId, { limit: 100 });
        if (seq !== dataSeq) return;
        rememberOptions(options.items);
      }
    } catch (err) {
      if (seq !== dataSeq) return;
      sessions.value = [];
      sources.value = [];
      dataError.value = messageOf(err, "项目会话暂不可用");
    }
  }

  async function createSession(
    projectId: number,
    input: { scope?: string; title?: string } = {},
  ): Promise<Conversation> {
    const conv = await createProjectConversation(projectId, input);
    if (dataProjectId.value === projectId) sessions.value = [conv, ...sessions.value];
    return conv;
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
  function pinKey(projectId: number, conversationId: number | null): string {
    return `${projectId}:${conversationId ?? "new"}`;
  }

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
    };
  }

  function projectItems(): ContextItem[] {
    return sources.value.map((s) => {
      const cached = optionCache.value[contextKey(s)];
      return {
        kind: s.kind,
        source_id: s.source_id,
        version: s.version,
        title: s.title || cached?.title || "已选资料",
        owner: cached?.owner || ownerLabel(),
        preview: cached?.preview || "",
        state: "project" as const,
      };
    });
  }

  function sessionItems(projectId: number, conversationId: number | null): ContextItem[] {
    return sessionPins.value[pinKey(projectId, conversationId)] ?? [];
  }

  /** 合并三态：同一资料只出现一次，优先级 项目默认 > 会话固定 > 本轮。 */
  function itemsFor(projectId: number | null, conversationId: number | null): ContextItem[] {
    if (projectId === null) return [];
    loadLocal();
    const merged = new Map<string, ContextItem>();
    for (const item of turnItems.value) merged.set(contextKey(item), item);
    for (const item of sessionItems(projectId, conversationId)) merged.set(contextKey(item), item);
    for (const item of projectItems()) merged.set(contextKey(item), item);
    return Array.from(merged.values());
  }

  function stateOf(
    projectId: number | null,
    conversationId: number | null,
    key: string,
  ): ContextState | null {
    return itemsFor(projectId, conversationId).find((i) => contextKey(i) === key)?.state ?? null;
  }

  function onlySelected(projectId: number | null): boolean {
    if (projectId === null) return false;
    loadLocal();
    return onlySelectedByProject.value[String(projectId)] === true;
  }

  function setOnlySelected(projectId: number, value: boolean) {
    loadLocal();
    const next = { ...onlySelectedByProject.value };
    if (value) next[String(projectId)] = true;
    else delete next[String(projectId)];
    onlySelectedByProject.value = next;
    saveLocal();
  }

  function dropEverywhere(key: string): { wasProject: boolean } {
    const before = sources.value.length;
    sources.value = sources.value.filter((s) => contextKey(s) !== key);
    turnItems.value = turnItems.value.filter((i) => contextKey(i) !== key);
    const nextPins: Record<string, ContextItem[]> = {};
    for (const [k, list] of Object.entries(sessionPins.value)) {
      const filtered = list.filter((i) => contextKey(i) !== key);
      if (filtered.length) nextPins[k] = filtered;
    }
    sessionPins.value = nextPins;
    saveLocal();
    return { wasProject: sources.value.length !== before };
  }

  /**
   * 串行落库：入队时捕获 projectId + revision + items，链上逐个提交。
   * - 响应只在「项目未切换且未重新加载」时回写视图，跨项目迟到的响应一律丢弃；
   * - 同一项目内沿用链上最新 revision，避免自己和自己 409；
   * - 失败以后端为准回读，同样只在项目未切换时进行。
   */
  function persistDefaults(): Promise<void> {
    const projectId = dataProjectId.value;
    if (projectId === null) return persistChain;
    const snapshot = {
      seq: dataSeq,
      revision: sourcesRevision.value,
      items: sources.value.map((s) => ({ ...s })),
    };
    persistChain = persistChain.then(async () => {
      const current = () => dataSeq === snapshot.seq && dataProjectId.value === projectId;
      try {
        const res = await replaceProjectSources(projectId, {
          expected_revision: current() ? sourcesRevision.value : snapshot.revision,
          sources: snapshot.items,
        });
        if (!current()) return;
        sources.value = res.items;
        sourcesRevision.value = res.revision;
        sourcesError.value = "";
      } catch (err) {
        if (!current()) return;
        const conflict = err instanceof ApiError && err.code === "REVISION_CONFLICT";
        const gone = err instanceof ApiError && err.status === 404;
        try {
          await reloadSources(projectId);
        } catch {
          /* 回读失败：保留本地视图 */
        }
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
    rememberOptions([option]);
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
    rememberOptions([option]);
    const { wasProject } = dropEverywhere(key);
    const item = toItem(option, state);
    if (state === "turn") {
      turnItems.value = [...turnItems.value, item];
    } else if (state === "session") {
      const k = pinKey(projectId, conversationId);
      sessionPins.value = { ...sessionPins.value, [k]: [...(sessionPins.value[k] ?? []), item] };
    } else {
      sources.value = [
        ...sources.value.filter((s) => contextKey(s) !== key),
        { kind: option.kind, source_id: option.source_id, version: option.version, mode: "default", title: option.title },
      ];
    }
    saveLocal();
    if (wasProject || state === "project") await persistDefaults();
  }

  async function removeItem(
    projectId: number,
    conversationId: number | null,
    key: string,
  ): Promise<void> {
    loadLocal();
    const wasProject = sources.value.some((s) => contextKey(s) === key);
    dropEverywhere(key);
    if (wasProject) await persistDefaults();
    void conversationId;
  }

  function clearTurn() {
    if (!turnItems.value.length) return;
    turnItems.value = [];
    saveLocal();
  }

  /** 新会话拿到 id 后，把「会话固定」从临时槽迁到真实会话。 */
  function adoptNewSessionPins(projectId: number, conversationId: number) {
    loadLocal();
    const from = pinKey(projectId, null);
    const to = pinKey(projectId, conversationId);
    const pending = sessionPins.value[from];
    if (!pending?.length) return;
    const next = { ...sessionPins.value };
    delete next[from];
    next[to] = [...pending, ...(next[to] ?? [])];
    sessionPins.value = next;
    saveLocal();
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
    dataError,
    sourcesError,
    pinned,
    turnItems,
    sessionPins,
    optionCache,
    defaultProject,
    projectSessions,
    legacySessions,
    pinnedSessions,
    projectById,
    isLegacy,
    loadLocal,
    saveLocal,
    resetLocal,
    loadProjects,
    createProject,
    loadProjectData,
    createSession,
    isPinned,
    togglePin,
    itemsFor,
    stateOf,
    onlySelected,
    setOnlySelected,
    toggleOption,
    setItemState,
    removeItem,
    clearTurn,
    adoptNewSessionPins,
  };
});
