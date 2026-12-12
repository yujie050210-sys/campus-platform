import {
  cancelLocalGatewayChat,
  DesktopBridgeError,
  isTauriRuntime,
  listenDesktopEvent,
  listLocalGatewayModels,
  registerActiveGatewayRequest,
  startLocalGatewayChat,
  unregisterActiveGatewayRequest,
  type DesktopGatewayChatMessage,
  type DesktopGatewayChunkPayload,
  type DesktopGatewayDonePayload,
  type DesktopGatewayErrorPayload,
  type DesktopLoopbackHost,
} from "./desktop";
import type { LlmLocalPreset } from "./types";

export { isTauriRuntime };

export type LocalGatewayErrorCode =
  | "INVALID_LOOPBACK_URL"
  | "MIXED_CONTENT_BLOCKED"
  | "LOCAL_GATEWAY_TIMEOUT"
  | "LOCAL_GATEWAY_CORS_OR_UNREACHABLE"
  | "LOCAL_GATEWAY_HTTP_ERROR"
  | "LOCAL_GATEWAY_INVALID_RESPONSE"
  | "LOCAL_MODEL_NOT_FOUND"
  | "LOCAL_GATEWAY_INVALID_TARGET"
  | "LOCAL_GATEWAY_UNREACHABLE"
  | "LOCAL_GATEWAY_REDIRECT_BLOCKED"
  | "LOCAL_GATEWAY_RESPONSE_TOO_LARGE"
  | "LOCAL_GATEWAY_CANCELLED"
  | "LOCAL_GATEWAY_BACKPRESSURE";

export class LocalGatewayError extends Error {
  code: LocalGatewayErrorCode;
  status?: number;

  constructor(code: LocalGatewayErrorCode, message: string, status?: number) {
    super(message);
    this.name = "LocalGatewayError";
    this.code = code;
    this.status = status;
  }
}

export const LOCAL_GATEWAY_MAX_BYTES = 1_048_576;
export const LOCAL_GATEWAY_MAX_MODELS = 200;

export const LOCAL_GATEWAY_PRESETS: Record<
  LlmLocalPreset,
  { label: string; baseUrl: string; port: number }
> = {
  magpie: { label: "Magpie 本机网关", baseUrl: "http://127.0.0.1:3425/v1", port: 3425 },
  ollama: { label: "Ollama", baseUrl: "http://127.0.0.1:11434/v1", port: 11434 },
  lmstudio: { label: "LM Studio", baseUrl: "http://127.0.0.1:1234/v1", port: 1234 },
};

/** Reserved hook point re-exported from ./desktop (single source of truth). */

const PRESET_BY_PORT: Record<number, LlmLocalPreset> = {
  3425: "magpie",
  11434: "ollama",
  1234: "lmstudio",
};

const KNOWN_GATEWAY_ERROR_CODES = new Set<LocalGatewayErrorCode>([
  "INVALID_LOOPBACK_URL",
  "MIXED_CONTENT_BLOCKED",
  "LOCAL_GATEWAY_TIMEOUT",
  "LOCAL_GATEWAY_CORS_OR_UNREACHABLE",
  "LOCAL_GATEWAY_HTTP_ERROR",
  "LOCAL_GATEWAY_INVALID_RESPONSE",
  "LOCAL_MODEL_NOT_FOUND",
  "LOCAL_GATEWAY_INVALID_TARGET",
  "LOCAL_GATEWAY_UNREACHABLE",
  "LOCAL_GATEWAY_REDIRECT_BLOCKED",
  "LOCAL_GATEWAY_RESPONSE_TOO_LARGE",
  "LOCAL_GATEWAY_CANCELLED",
  "LOCAL_GATEWAY_BACKPRESSURE",
]);

function mapDesktopGatewayError(err: unknown): LocalGatewayError {
  if (err instanceof LocalGatewayError) return err;
  if (err instanceof DesktopBridgeError) {
    const code = KNOWN_GATEWAY_ERROR_CODES.has(err.code as LocalGatewayErrorCode)
      ? (err.code as LocalGatewayErrorCode)
      : "LOCAL_GATEWAY_UNREACHABLE";
    return new LocalGatewayError(code, err.message);
  }
  return new LocalGatewayError("LOCAL_GATEWAY_UNREACHABLE", "本机网关请求失败");
}

/** 从预设或环回地址提取 Rust 受限网关枚举（生产态严禁向 Rust 传递任意 URL 字符串）。 */
export function resolveDesktopGatewayTarget(
  baseUrl: string,
  explicitPreset?: LlmLocalPreset,
): { preset: LlmLocalPreset; loopbackHost: DesktopLoopbackHost; canonicalBaseUrl: string } {
  const trimmed = (baseUrl ?? "").trim();
  let loopbackHost: DesktopLoopbackHost = "ipv4";
  let inferredPreset: LlmLocalPreset | undefined = explicitPreset;

  if (trimmed) {
    const normalized = validateAndNormalizeLoopbackUrl(trimmed);
    const parsed = new URL(normalized);
    const host = parsed.hostname.toLowerCase();
    if (host === "localhost") loopbackHost = "localhost";
    else if (host === "[::1]" || host === "::1") loopbackHost = "ipv6";
    else loopbackHost = "ipv4";

    const port = Number(parsed.port);
    const portPreset = PRESET_BY_PORT[port];
    if (!portPreset) {
      throw new LocalGatewayError(
        "LOCAL_GATEWAY_INVALID_TARGET",
        "桌面端本机网关仅允许固定预设端口（Magpie:3425 / Ollama:11434 / LM Studio:1234）",
      );
    }
    inferredPreset = explicitPreset ?? portPreset;
    if (explicitPreset && portPreset !== explicitPreset) {
      throw new LocalGatewayError(
        "LOCAL_GATEWAY_INVALID_TARGET",
        `预设「${explicitPreset}」与端口 ${port} 不匹配`,
      );
    }
  }

  const preset: LlmLocalPreset = inferredPreset ?? "magpie";
  const hostLiteral = loopbackHost === "ipv6" ? "[::1]" : "127.0.0.1";
  return {
    preset,
    loopbackHost,
    canonicalBaseUrl: `http://${hostLiteral}:${LOCAL_GATEWAY_PRESETS[preset].port}/v1`,
  };
}

/**
 * Strictly validate and normalize a local loopback gateway URL.
 * Rejects missing explicit ports (checking raw authority before URL() strips :80/:443),
 * userinfo, query/hash, non-loopback hosts, and mixed-content http from https page.
 */
export function validateAndNormalizeLoopbackUrl(raw: string): string {
  const trimmed = (raw ?? "").trim();
  if (!trimmed || /[\s\u0000-\u001f]/.test(trimmed)) {
    throw new LocalGatewayError("INVALID_LOOPBACK_URL", "请输入有效的本机网关地址");
  }

  const rawMatch = /^(https?):\/\/([^/?#]*)(\/[^?#]*)?([?#].*)?$/i.exec(trimmed);
  if (!rawMatch) {
    throw new LocalGatewayError("INVALID_LOOPBACK_URL", "仅支持 http:// 或 https:// 本机回环地址");
  }

  const rawScheme = rawMatch[1].toLowerCase();
  const rawAuthority = rawMatch[2];
  const rawPath = rawMatch[3] ?? "";
  const rawQueryOrHash = rawMatch[4] ?? "";

  if (rawQueryOrHash || !rawAuthority || rawAuthority.includes("@")) {
    throw new LocalGatewayError(
      "INVALID_LOOPBACK_URL",
      "本机地址不得包含用户名、密码、查询参数或锚点",
    );
  }

  let rawHost = "";
  let rawPort = "";
  if (rawAuthority.startsWith("[")) {
    const v6Match = /^\[([^\]]+)\]:(\d+)$/.exec(rawAuthority);
    if (!v6Match) {
      throw new LocalGatewayError("INVALID_LOOPBACK_URL", "IPv6 回环地址必须显式指定端口");
    }
    rawHost = v6Match[1].toLowerCase();
    rawPort = v6Match[2];
    if (rawHost !== "::1") {
      throw new LocalGatewayError("INVALID_LOOPBACK_URL", "仅允许本机回环地址 (127.0.0.1 / localhost / [::1])");
    }
  } else {
    const v4Match = /^([^:]+):(\d+)$/.exec(rawAuthority);
    if (!v4Match) {
      throw new LocalGatewayError("INVALID_LOOPBACK_URL", "必须显式指定端口号，例如 http://127.0.0.1:11434/v1");
    }
    rawHost = v4Match[1].toLowerCase();
    rawPort = v4Match[2];
    if (rawHost !== "127.0.0.1" && rawHost !== "localhost") {
      throw new LocalGatewayError("INVALID_LOOPBACK_URL", "仅允许本机回环地址 (127.0.0.1 / localhost / [::1])");
    }
  }

  const portNum = Number(rawPort);
  if (!/^\d+$/.test(rawPort) || !Number.isInteger(portNum) || portNum < 1 || portNum > 65535) {
    throw new LocalGatewayError("INVALID_LOOPBACK_URL", "端口号必须为 1–65535 的整数");
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new LocalGatewayError("INVALID_LOOPBACK_URL", "无法解析本机网关地址");
  }

  const parsedHost = parsed.hostname.toLowerCase();
  if (
    (parsed.protocol !== "http:" && parsed.protocol !== "https:") ||
    parsed.username !== "" ||
    parsed.password !== "" ||
    parsed.search !== "" ||
    parsed.hash !== "" ||
    (parsedHost !== "127.0.0.1" &&
      parsedHost !== "localhost" &&
      parsedHost !== "[::1]" &&
      parsedHost !== "::1")
  ) {
    throw new LocalGatewayError("INVALID_LOOPBACK_URL", "本机网关地址校验未通过");
  }

  if (
    typeof window !== "undefined" &&
    window.location?.protocol === "https:" &&
    rawScheme === "http"
  ) {
    throw new LocalGatewayError(
      "MIXED_CONTENT_BLOCKED",
      "当前页面为 HTTPS，浏览器拦截对 HTTP 本机地址的混合内容请求",
    );
  }

  const normalizedAuthority = rawAuthority.startsWith("[")
    ? `[${rawHost}]:${portNum}`
    : `${rawHost}:${portNum}`;
  const cleanPath = rawPath.replace(/\/+$/, "");
  return `${rawScheme}://${normalizedAuthority}${cleanPath}`;
}

async function readJsonWithByteLimit(
  res: Response,
  maxBytes = LOCAL_GATEWAY_MAX_BYTES,
  signal?: AbortSignal,
): Promise<unknown> {
  signal?.throwIfAborted();
  const contentLenHeader = res.headers?.get?.("content-length");
  if (contentLenHeader) {
    const declared = Number(contentLenHeader);
    if (Number.isFinite(declared) && declared > maxBytes) {
      throw new LocalGatewayError(
        "LOCAL_GATEWAY_INVALID_RESPONSE",
        `本机网关响应超过 ${maxBytes} 字节上限`,
      );
    }
  }

  let text = "";
  if (res.body && typeof res.body.getReader === "function") {
    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let totalBytes = 0;
    const chunks: string[] = [];
    const cancelReader = () => { void reader.cancel().catch(() => {}); };
    signal?.addEventListener("abort", cancelReader, { once: true });
    try {
      while (true) {
        signal?.throwIfAborted();
        const { done, value } = await reader.read();
        signal?.throwIfAborted();
        if (done) break;
        if (value) {
          totalBytes += value.byteLength;
          if (totalBytes > maxBytes) {
            cancelReader();
            throw new LocalGatewayError(
              "LOCAL_GATEWAY_INVALID_RESPONSE",
              `本机网关响应流超过 ${maxBytes} 字节上限`,
            );
          }
          chunks.push(decoder.decode(value, { stream: true }));
        }
      }
    } finally {
      signal?.removeEventListener("abort", cancelReader);
      reader.releaseLock();
    }
    chunks.push(decoder.decode());
    text = chunks.join("");
  } else {
    const buf = await res.arrayBuffer();
    signal?.throwIfAborted();
    if (buf.byteLength > maxBytes) {
      throw new LocalGatewayError(
        "LOCAL_GATEWAY_INVALID_RESPONSE",
        `本机网关响应超过 ${maxBytes} 字节上限`,
      );
    }
    text = new TextDecoder("utf-8").decode(buf);
  }

  try {
    return JSON.parse(text);
  } catch {
    throw new LocalGatewayError(
      "LOCAL_GATEWAY_INVALID_RESPONSE",
      "本机网关返回非 JSON 响应",
    );
  }
}

/** Parse OpenAI `/v1/models` and Ollama `/api/tags` payloads, deduplicated and capped at 200 items. */
export function parseGatewayModels(payload: unknown): string[] {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    throw new LocalGatewayError("LOCAL_GATEWAY_INVALID_RESPONSE", "本机网关响应格式无效");
  }
  const obj = payload as Record<string, unknown>;
  const rawNames: string[] = [];

  if (Array.isArray(obj.data)) {
    for (const item of obj.data) {
      if (item && typeof item === "object" && typeof (item as { id?: unknown }).id === "string") {
        rawNames.push((item as { id: string }).id);
      }
    }
  } else if (Array.isArray(obj.models)) {
    for (const item of obj.models) {
      if (!item || typeof item !== "object") continue;
      const rec = item as { name?: unknown; model?: unknown };
      if (typeof rec.name === "string") rawNames.push(rec.name);
      else if (typeof rec.model === "string") rawNames.push(rec.model);
    }
  } else {
    throw new LocalGatewayError("LOCAL_GATEWAY_INVALID_RESPONSE", "本机网关缺少模型列表字段");
  }

  const seen = new Set<string>();
  const models: string[] = [];
  for (const name of rawNames) {
    const clean = name.trim();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    models.push(clean);
    if (models.length >= LOCAL_GATEWAY_MAX_MODELS) break;
  }
  return models;
}

async function fetchLoopbackEndpoint(
  url: string,
  timeoutMs: number,
  externalSignal?: AbortSignal,
): Promise<{ ok: boolean; status: number; payload: unknown }> {
  if (externalSignal?.aborted) {
    throw new LocalGatewayError("LOCAL_GATEWAY_TIMEOUT", "请求已取消");
  }
  const controller = new AbortController();
  let timedOut = false;
  let rejectAbort!: (reason: unknown) => void;
  const aborted = new Promise<never>((_resolve, reject) => { rejectAbort = reject; });
  const onAbort = () => rejectAbort(controller.signal.reason);
  controller.signal.addEventListener("abort", onAbort, { once: true });
  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    externalSignal.addEventListener("abort", onExternalAbort, { once: true });
  }
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    return await Promise.race([
      (async () => {
        const res = await fetch(url, {
          method: "GET",
          redirect: "error",
          credentials: "omit",
          cache: "no-store",
          signal: controller.signal,
        });
        const payload = res.ok
          ? await readJsonWithByteLimit(res, LOCAL_GATEWAY_MAX_BYTES, controller.signal)
          : null;
        return { ok: res.ok, status: res.status, payload };
      })(),
      aborted,
    ]);
  } catch (err) {
    if (timedOut || controller.signal.aborted || (err instanceof Error && err.name === "AbortError")) {
      throw new LocalGatewayError(
        "LOCAL_GATEWAY_TIMEOUT",
        `连接本机网关超时（>${timeoutMs}ms）`,
      );
    }
    if (err instanceof LocalGatewayError) throw err;
    throw new LocalGatewayError(
      "LOCAL_GATEWAY_CORS_OR_UNREACHABLE",
      "无法连接本机网关，请检查服务是否启动以及 CORS 配置",
    );
  } finally {
    clearTimeout(timer);
    controller.signal.removeEventListener("abort", onAbort);
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
}

function buildEndpointUrls(normalizedBaseUrl: string): {
  modelsUrl: string;
  ollamaTagsUrl: string;
} {
  const parsed = new URL(normalizedBaseUrl);
  const pathNoSlash = normalizedBaseUrl.replace(/\/+$/, "");
  const modelsUrl = pathNoSlash.endsWith("/v1")
    ? `${pathNoSlash}/models`
    : `${pathNoSlash}/v1/models`;
  // Preserve raw authority including :80/:443 if specified
  const authMatch = /^(https?:\/\/[^/]+)/i.exec(normalizedBaseUrl);
  const origin = authMatch ? authMatch[1] : parsed.origin;
  return {
    modelsUrl,
    ollamaTagsUrl: `${origin}/api/tags`,
  };
}

/** Fetch available models from a single loopback gateway endpoint. */
export async function fetchLocalGatewayModels(
  baseUrl: string,
  options?: {
    preset?: LlmLocalPreset;
    timeoutMs?: number;
    signal?: AbortSignal;
  },
): Promise<{ baseUrl: string; models: string[]; endpointUsed: string }> {
  if (isTauriRuntime()) {
    if (options?.signal?.aborted) {
      throw new LocalGatewayError("LOCAL_GATEWAY_CANCELLED", "请求已取消");
    }
    const target = resolveDesktopGatewayTarget(baseUrl, options?.preset);
    try {
      const res = await listLocalGatewayModels({
        preset: target.preset,
        loopback_host: target.loopbackHost,
      });
      if (options?.signal?.aborted) {
        throw new LocalGatewayError("LOCAL_GATEWAY_CANCELLED", "请求已取消");
      }
      return {
        baseUrl: target.canonicalBaseUrl,
        models: Array.isArray(res.models) ? res.models.slice(0, LOCAL_GATEWAY_MAX_MODELS) : [],
        endpointUsed: res.endpoint_used || `${target.canonicalBaseUrl}/models`,
      };
    } catch (err) {
      throw mapDesktopGatewayError(err);
    }
  }

  const normalized = validateAndNormalizeLoopbackUrl(baseUrl);
  const timeoutMs = options?.timeoutMs ?? 3000;
  const { modelsUrl, ollamaTagsUrl } = buildEndpointUrls(normalized);

  let endpointUsed = modelsUrl;
  let res = await fetchLoopbackEndpoint(modelsUrl, timeoutMs, options?.signal);

  if (res.status === 404 && options?.preset === "ollama") {
    endpointUsed = ollamaTagsUrl;
    res = await fetchLoopbackEndpoint(ollamaTagsUrl, timeoutMs, options?.signal);
  }

  if (!res.ok) {
    throw new LocalGatewayError(
      "LOCAL_GATEWAY_HTTP_ERROR",
      `本机网关返回错误状态 HTTP ${res.status}`,
      res.status,
    );
  }

  const models = parseGatewayModels(res.payload);
  return { baseUrl: normalized, models, endpointUsed };
}

export interface DiscoveredLocalGateway {
  preset: LlmLocalPreset;
  baseUrl: string;
  ok: boolean;
  models: string[];
  errorCode?: LocalGatewayErrorCode;
}

/** Probe known local gateway presets (Magpie, Ollama, LM Studio) concurrently with 2500ms cap. */
export async function discoverLocalGateways(options?: {
  timeoutMs?: number;
  signal?: AbortSignal;
}): Promise<DiscoveredLocalGateway[]> {
  const timeoutMs = options?.timeoutMs ?? 2500;
  const presets: LlmLocalPreset[] = ["magpie", "ollama", "lmstudio"];

  return Promise.all(
    presets.map(async (preset) => {
      const targetUrl = LOCAL_GATEWAY_PRESETS[preset].baseUrl;
      try {
        const res = await fetchLocalGatewayModels(targetUrl, {
          preset,
          timeoutMs,
          signal: options?.signal,
        });
        return {
          preset,
          baseUrl: res.baseUrl,
          ok: true,
          models: res.models,
        };
      } catch (err) {
        const errorCode: LocalGatewayErrorCode =
          err instanceof LocalGatewayError ? err.code : "LOCAL_GATEWAY_CORS_OR_UNREACHABLE";
        return {
          preset,
          baseUrl: targetUrl,
          ok: false,
          models: [],
          errorCode,
        };
      }
    }),
  );
}

/** Client-side verification for local_gateway connections after server test check_required. */
export async function testLocalGatewayConnection(
  baseUrl: string,
  modelName?: string,
  options?: {
    preset?: LlmLocalPreset;
    timeoutMs?: number;
    signal?: AbortSignal;
  },
): Promise<{ ok: true; models: string[]; matchedModel: string | null }> {
  const res = await fetchLocalGatewayModels(baseUrl, options);
  const targetModel = (modelName ?? "").trim();
  if (targetModel && !res.models.includes(targetModel)) {
    throw new LocalGatewayError(
      "LOCAL_MODEL_NOT_FOUND",
      `本机服务已连通，但未找到模型「${targetModel}」`,
    );
  }
  return {
    ok: true,
    models: res.models,
    matchedModel: targetModel || null,
  };
}

export interface StreamLocalGatewayChatParams {
  requestId?: string;
  preset: LlmLocalPreset;
  loopbackHost?: DesktopLoopbackHost;
  model: string;
  messages: DesktopGatewayChatMessage[];
  temperature?: number;
  maxTokens?: number;
  topP?: number;
  signal?: AbortSignal;
  onChunk?: (delta: string, accumulated: string) => void;
}

export interface StreamLocalGatewayChatResult {
  requestId: string;
  text: string;
  finishReason: string | null;
}

function generateGatewayRequestId(): string {
  const rand = Math.random().toString(36).slice(2, 10);
  const ts = Date.now().toString(36);
  const raw = `lgw_${ts}_${rand}`.replace(/[^A-Za-z0-9_-]/g, "");
  return raw.slice(0, 48);
}

/**
 * M4-A 桌面端经由 Rust 受限环回网关执行流式本机聊天（§5.3）：
 * - 先挂接 chunk/done/error 事件监听再调用 `local_gateway_chat_start`，避免首帧竞态丢失；
 * - 任何路径退出均清理全部监听并注销活跃流；
 * - 支持 `AbortSignal` 联动调用幂等 `local_gateway_cancel`。
 */
export async function streamLocalGatewayChat(
  params: StreamLocalGatewayChatParams,
): Promise<StreamLocalGatewayChatResult> {
  if (!isTauriRuntime()) {
    throw new LocalGatewayError("LOCAL_GATEWAY_UNREACHABLE", "本机流式网关仅在桌面客户端可用");
  }
  if (params.signal?.aborted) {
    throw new LocalGatewayError("LOCAL_GATEWAY_CANCELLED", "本机模型生成已取消");
  }

  const requestId = params.requestId || generateGatewayRequestId();
  registerActiveGatewayRequest(requestId);

  let unlistenChunk: (() => void) | null = null;
  let unlistenDone: (() => void) | null = null;
  let unlistenError: (() => void) | null = null;
  let accumulated = "";

  const cleanup = () => {
    unregisterActiveGatewayRequest(requestId);
    try { unlistenChunk?.(); } catch { /* ignore */ }
    try { unlistenDone?.(); } catch { /* ignore */ }
    try { unlistenError?.(); } catch { /* ignore */ }
    unlistenChunk = null;
    unlistenDone = null;
    unlistenError = null;
  };

  return new Promise<StreamLocalGatewayChatResult>((resolve, reject) => {
    let settled = false;
    const finishResolve = (res: StreamLocalGatewayChatResult) => {
      if (settled) return;
      settled = true;
      params.signal?.removeEventListener("abort", onAbort);
      cleanup();
      resolve(res);
    };
    const finishReject = (err: LocalGatewayError) => {
      if (settled) return;
      settled = true;
      params.signal?.removeEventListener("abort", onAbort);
      cleanup();
      reject(err);
    };
    const onAbort = () => {
      void cancelLocalGatewayChat(requestId).catch(() => {});
      finishReject(new LocalGatewayError("LOCAL_GATEWAY_CANCELLED", "本机模型生成已取消"));
    };
    params.signal?.addEventListener("abort", onAbort, { once: true });

    void (async () => {
      try {
        unlistenChunk = await listenDesktopEvent<DesktopGatewayChunkPayload>(
          "local-gateway://chunk",
          (payload) => {
            if (settled || !payload || payload.request_id !== requestId) return;
            accumulated += payload.delta;
            params.onChunk?.(payload.delta, accumulated);
          },
        );
        unlistenDone = await listenDesktopEvent<DesktopGatewayDonePayload>(
          "local-gateway://done",
          (payload) => {
            if (settled || !payload || payload.request_id !== requestId) return;
            finishResolve({
              requestId,
              text: payload.text,
              finishReason: payload.finish_reason ?? null,
            });
          },
        );
        unlistenError = await listenDesktopEvent<DesktopGatewayErrorPayload>(
          "local-gateway://error",
          (payload) => {
            if (settled || !payload || payload.request_id !== requestId) return;
            const code = KNOWN_GATEWAY_ERROR_CODES.has(payload.code as LocalGatewayErrorCode)
              ? (payload.code as LocalGatewayErrorCode)
              : "LOCAL_GATEWAY_INVALID_RESPONSE";
            finishReject(new LocalGatewayError(code, payload.message || "本机模型生成失败"));
          },
        );

        if (settled) return;
        await startLocalGatewayChat({
          request_id: requestId,
          preset: params.preset,
          loopback_host: params.loopbackHost ?? "ipv4",
          model: params.model,
          messages: params.messages,
          temperature: params.temperature,
          max_tokens: params.maxTokens,
          top_p: params.topP,
        });
      } catch (err) {
        finishReject(mapDesktopGatewayError(err));
      }
    })();
  });
}

export async function cancelDesktopLocalGatewayStream(requestId: string): Promise<boolean> {
  if (!isTauriRuntime() || !requestId) return false;
  try {
    const res = await cancelLocalGatewayChat(requestId);
    return Boolean(res.cancelled);
  } catch {
    return false;
  }
}
