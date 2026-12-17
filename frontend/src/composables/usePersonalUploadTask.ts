import { onBeforeUnmount, reactive, watch } from "vue";
import { api, ApiError } from "../api/client";
import type {
  LibraryDocument,
  PersonalDocumentUploadResponse,
  PersonalIngestionTask,
} from "../api/types";
import { getAuthSessionGen, isSessionStaleError } from "../offline/network";
import { useAuth } from "../stores/auth";

export type PersonalUploadPhase =
  | "idle"
  | "uploading"
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "canceled"
  | "unconfirmed";

export interface PersonalUploadState {
  phase: PersonalUploadPhase;
  documentId: number | null;
  documentTitle: string;
  taskId: number | null;
  task: PersonalIngestionTask | null;
  message: string;
  error: string;
  pollCount: number;
  refreshing: boolean;
}

export interface UsePersonalUploadTaskOptions {
  pollIntervalMs?: number;
  maxPolls?: number;
  onSucceeded?: (payload: {
    documentId: number | null;
    documentTitle: string;
    document: LibraryDocument | null;
    task: PersonalIngestionTask;
  }) => void | Promise<void>;
  onManualListRefresh?: () => void | Promise<void>;
}

const KNOWN_ACTIVE = new Set(["queued", "running"]);
const KNOWN_FAILED = new Set(["failed", "dead_letter"]);
const KNOWN_CANCELED = new Set(["canceled", "cancelled"]);

export function usePersonalUploadTask(options: UsePersonalUploadTaskOptions = {}) {
  const auth = useAuth();
  const pollIntervalMs = options.pollIntervalMs ?? 1500;
  const maxPolls = options.maxPolls ?? 20;

  const state = reactive<PersonalUploadState>({
    phase: "idle",
    documentId: null,
    documentTitle: "",
    taskId: null,
    task: null,
    message: "",
    error: "",
    pollCount: 0,
    refreshing: false,
  });

  let runToken = 0;
  let disposed = false;
  let pollTimer: ReturnType<typeof setTimeout> | null = null;
  let activeController: AbortController | null = null;
  let lastDocument: LibraryDocument | null = null;

  interface CapturedContext {
    token: number;
    workspaceId: string;
    generation: number;
    authGen: number;
  }

  function captureContext(token: number): CapturedContext {
    return {
      token,
      workspaceId: auth.workspaceId || "",
      generation: auth.generation,
      authGen: getAuthSessionGen(),
    };
  }

  function isContextValid(ctx: CapturedContext): boolean {
    if (disposed || ctx.token !== runToken) return false;
    if (getAuthSessionGen() !== ctx.authGen) return false;
    if ((auth.workspaceId || "") !== ctx.workspaceId) return false;
    if (auth.generation !== ctx.generation) return false;
    if (auth.sessionExpired || auth.staleWorkspace) return false;
    return true;
  }

  function clearTimer() {
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function abortInFlight() {
    if (activeController) {
      activeController.abort();
      activeController = null;
    }
  }

  function cancel(mode: "reset" | "dispose" = "reset") {
    runToken += 1;
    clearTimer();
    abortInFlight();
    if (mode === "dispose") {
      disposed = true;
      return;
    }
    lastDocument = null;
    state.phase = "idle";
    state.documentId = null;
    state.documentTitle = "";
    state.taskId = null;
    state.task = null;
    state.message = "";
    state.error = "";
    state.pollCount = 0;
    state.refreshing = false;
  }

  function applyTaskStatus(
    task: PersonalIngestionTask | null | undefined,
    taskId: number | null,
    docTitle: string,
    ctx: CapturedContext,
  ): PersonalUploadPhase {
    if (!task || typeof task !== "object" || typeof task.status !== "string" || !task.status) {
      state.phase = "unconfirmed";
      state.task = null;
      state.message = `《${docTitle}》已提交，但未返回有效任务状态（状态待确认，请勿重复上传）。`;
      state.error = "";
      return "unconfirmed";
    }

    if (taskId != null && typeof task.id === "number" && task.id !== taskId) {
      state.phase = "unconfirmed";
      state.message = `《${docTitle}》任务编号校验不一致，请手动刷新确认状态。`;
      state.error = "";
      return "unconfirmed";
    }

    state.task = task;
    const st = task.status;

    if (st === "succeeded") {
      state.phase = "succeeded";
      state.error = "";
      state.message = `《${docTitle}》已上传并解析完成。`;
      void Promise.resolve(
        options.onSucceeded?.({
          documentId: state.documentId,
          documentTitle: docTitle,
          document: lastDocument,
          task,
        }),
      );
      return "succeeded";
    }

    if (KNOWN_ACTIVE.has(st)) {
      const nextPhase = st === "running" ? "running" : "queued";
      state.phase = nextPhase;
      state.error = "";
      state.message =
        nextPhase === "running"
          ? `《${docTitle}》正在解析并建立索引…`
          : `已接收《${docTitle}》，排队等待解析中…`;
      scheduleNextPoll(task.id ?? taskId, docTitle, ctx);
      return nextPhase;
    }

    if (KNOWN_FAILED.has(st)) {
      state.phase = "failed";
      const detail = task.error_message?.trim() || (st === "dead_letter" ? "任务已进入死信队列" : "文档解析失败");
      state.error = detail;
      state.message =
        st === "dead_letter"
          ? `《${docTitle}》解析任务已进入死信：${detail}`
          : `《${docTitle}》解析失败：${detail}`;
      return "failed";
    }

    if (KNOWN_CANCELED.has(st)) {
      state.phase = "canceled";
      state.error = task.error_message?.trim() || "";
      state.message = `《${docTitle}》的解析任务已取消。`;
      return "canceled";
    }

    state.phase = "unconfirmed";
    state.error = "";
    state.message = `《${docTitle}》返回未知任务状态（${st}），状态待确认，请手动刷新检查。`;
    return "unconfirmed";
  }

  function scheduleNextPoll(taskId: number | null, docTitle: string, ctx: CapturedContext) {
    clearTimer();
    if (taskId == null) {
      state.phase = "unconfirmed";
      state.message = `《${docTitle}》缺少任务编号，状态待确认，请手动刷新列表确认。`;
      return;
    }
    if (state.pollCount >= maxPolls) {
      state.phase = "unconfirmed";
      state.message = `《${docTitle}》仍在后台处理中（状态待确认），请稍后手动刷新，无需重新上传文件。`;
      return;
    }
    pollTimer = setTimeout(() => {
      pollTimer = null;
      void pollOnce(taskId, docTitle, ctx, false);
    }, pollIntervalMs);
  }

  async function pollOnce(
    taskId: number,
    docTitle: string,
    ctx: CapturedContext,
    manual: boolean,
  ): Promise<void> {
    if (!isContextValid(ctx)) return;
    abortInFlight();
    const controller = new AbortController();
    activeController = controller;
    if (manual) state.refreshing = true;
    else state.pollCount += 1;

    try {
      const task = await api<PersonalIngestionTask>(`/personal-documents/tasks/${taskId}`, {
        method: "GET",
        signal: controller.signal,
      });
      if (activeController === controller) activeController = null;
      if (!isContextValid(ctx)) return;
      if (!task || typeof task !== "object" || task.id !== taskId) {
        state.phase = "unconfirmed";
        state.message = `《${docTitle}》任务回包校验未通过，状态待确认，请手动刷新检查。`;
        return;
      }
      applyTaskStatus(task, taskId, docTitle, ctx);
    } catch (err) {
      if (activeController === controller) activeController = null;
      if (!isContextValid(ctx)) return;
      if (isSessionStaleError(err)) {
        cancel("reset");
        return;
      }
      if ((err as { name?: string })?.name === "AbortError") return;
      clearTimer();
      state.phase = "unconfirmed";
      state.error = err instanceof ApiError ? err.message : "查询任务状态失败";
      state.message = `《${docTitle}》状态待确认（${state.error}），可点击手动刷新，无需重复上传。`;
    } finally {
      if (manual && isContextValid(ctx)) state.refreshing = false;
    }
  }

  async function submitUpload(form: FormData, fallbackTitle: string): Promise<PersonalUploadPhase> {
    cancel("reset");
    const token = ++runToken;
    const ctx = captureContext(token);
    const controller = new AbortController();
    activeController = controller;

    state.phase = "uploading";
    state.documentTitle = fallbackTitle;
    state.message = `正在上传《${fallbackTitle}》…`;
    state.error = "";

    try {
      const res = await api<PersonalDocumentUploadResponse>("/personal-documents", {
        method: "POST",
        form,
        signal: controller.signal,
      });
      if (activeController === controller) activeController = null;
      if (!isContextValid(ctx)) return "idle";

      const docTitle = res?.document?.title?.trim() || fallbackTitle;
      const docId = typeof res?.document?.id === "number" ? res.document.id : null;
      const taskId =
        typeof res?.task_id === "number"
          ? res.task_id
          : typeof res?.task?.id === "number"
            ? res.task.id
            : null;

      lastDocument = res?.document ?? null;
      state.documentId = docId;
      state.documentTitle = docTitle;
      state.taskId = taskId;
      state.pollCount = 0;

      return applyTaskStatus(res?.task, taskId, docTitle, ctx);
    } catch (err) {
      if (activeController === controller) activeController = null;
      if (!isContextValid(ctx)) return "idle";
      if (isSessionStaleError(err)) {
        cancel("reset");
        return "idle";
      }
      if ((err as { name?: string })?.name === "AbortError") return "idle";
      state.phase = "failed";
      state.error = err instanceof ApiError ? err.message : "上传失败，请检查文件格式与网络后重试";
      state.message = `《${fallbackTitle}》上传失败：${state.error}`;
      return "failed";
    }
  }

  async function manualRefresh(): Promise<void> {
    if (state.refreshing) return;
    const ctx = captureContext(runToken);
    if (state.taskId != null) {
      clearTimer();
      state.pollCount = 0;
      await pollOnce(state.taskId, state.documentTitle || "当前文档", ctx, true);
      return;
    }
    if (options.onManualListRefresh) {
      state.refreshing = true;
      try {
        await options.onManualListRefresh();
      } finally {
        if (isContextValid(ctx)) state.refreshing = false;
      }
    }
  }

  watch(
    () => [auth.workspaceId, auth.generation, auth.sessionExpired, auth.staleWorkspace] as const,
    () => {
      if (state.phase !== "idle") {
        cancel("reset");
      }
    },
  );

  onBeforeUnmount(() => {
    cancel("dispose");
  });

  return {
    state,
    submitUpload,
    manualRefresh,
    cancel,
  };
}
