<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  discoverLocalGateways,
  fetchLocalGatewayModels,
  isTauriRuntime,
  LOCAL_GATEWAY_PRESETS,
  LocalGatewayError,
  testLocalGatewayConnection,
  type DiscoveredLocalGateway,
} from "../../api/localGateway";
import {
  deleteLlmSettings,
  fetchLlmSettings,
  saveLlmSettings,
  testLlmSettings,
} from "../../api/settings";
import type {
  LlmByokPreset,
  LlmLocalPreset,
  LlmMode,
  LlmPreset,
  LlmPutPayload,
  LlmSettings,
  LlmTestPayload,
} from "../../api/types";
import {
  getAuthSessionGen,
  isEffectiveOnline,
  isOnlineRef,
  isSessionStaleError,
} from "../../offline/network";
import { useAuth } from "../../stores/auth";
import { usePreferences } from "../../stores/preferences";

const auth = useAuth();
const preferences = usePreferences();
const online = computed(() => isOnlineRef.value);
const isDesktop = computed(() => isTauriRuntime());

const BYOK_PRESETS: Record<
  LlmByokPreset,
  { label: string; baseUrl: string; modelHint: string }
> = {
  deepseek: {
    label: "DeepSeek",
    baseUrl: "https://api.deepseek.com/v1",
    modelHint: "deepseek-chat",
  },
  qwen: {
    label: "通义千问 (Qwen)",
    baseUrl: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    modelHint: "qwen-plus",
  },
  siliconflow: {
    label: "硅基流动 (SiliconFlow)",
    baseUrl: "https://api.siliconflow.cn/v1",
    modelHint: "Qwen/Qwen2.5-7B-Instruct",
  },
  openai: {
    label: "OpenAI",
    baseUrl: "https://api.openai.com/v1",
    modelHint: "gpt-4o-mini",
  },
  custom: {
    label: "自定义兼容接口",
    baseUrl: "",
    modelHint: "必填模型名",
  },
};

const BACKEND_ERROR_MAP: Record<string, string> = {
  SSRF_BLOCKED: "模型地址被安全策略拦截，请检查地址或协议格式",
  API_KEY_MISSING: "缺少可用 API 密钥，请填写后重试",
  UPSTREAM_REJECTED: "上游模型服务拒绝了测试请求，请核对密钥或模型名称",
  UPSTREAM_UNREACHABLE: "无法连接到远程模型服务，请检查网络或地址",
  LLM_KEY_MASTER_MISSING: "服务端尚未配置加密主密钥，暂无法使用 BYOK",
  RATE_LIMITED: "测试过于频繁，请稍后再试",
};

const saved = ref<LlmSettings>({
  mode: "mock",
  provider_preset: "deepseek",
  base_url: "",
  model_name: "",
  api_key_mask: "",
  key_version: 1,
  has_key: false,
});

const mode = ref<LlmMode>("mock");
const providerPreset = ref<LlmPreset>("deepseek");
const baseUrl = ref("");
const modelName = ref("");
/** Ephemeral plaintext input: strictly kept in component memory and wiped aggressively. */
const apiKeyInput = ref("");
const keyRevision = ref(0);
const canReuseKey = computed(() =>
  saved.value.has_key && saved.value.mode === "byok" &&
  baseUrl.value.trim() === saved.value.base_url.trim(),
);
// A previously saved or typed key must never follow a change of endpoint.
watch(baseUrl, () => { apiKeyInput.value = ""; }, { flush: "sync" });
watch(apiKeyInput, () => { keyRevision.value++; }, { flush: "sync" });

const loadingLlm = ref(true);
const loadedLlm = ref(false);
const savingLlm = ref(false);
const testingLlm = ref(false);
const resettingLlm = ref(false);
const testedSignature = ref("");
const testStatusText = ref("");
const testStatusKind = ref<"ok" | "error" | "">("");

const discovering = ref(false);
const fetchingModels = ref(false);
const discoveredList = ref<DiscoveredLocalGateway[]>([]);
const localModels = ref<string[]>([]);

// QA preferences
const defaultRagScope = ref<"all" | "campus" | "personal">(preferences.prefs.default_rag_scope);
const savingQa = ref(false);

let unmounted = false;
let gatewayController: AbortController | null = null;

function abortGatewayRequests() {
  if (gatewayController) {
    try {
      gatewayController.abort();
    } catch {
      /* ignore */
    }
    gatewayController = null;
  }
}

onBeforeUnmount(() => {
  unmounted = true;
  apiKeyInput.value = "";
  abortGatewayRequests();
});

watch(
  () => [auth.user?.id, auth.sessionGen] as const,
  ([uid]) => {
    apiKeyInput.value = "";
    abortGatewayRequests();
    testStatusText.value = "";
    testStatusKind.value = "";
    discoveredList.value = [];
    localModels.value = [];
    if (uid != null && isEffectiveOnline()) {
      void loadLlm();
    }
  },
);

watch(
  () => preferences.prefs,
  (next) => {
    defaultRagScope.value = next.default_rag_scope;
  },
  { deep: true },
);

const currentSignature = computed(() =>
  JSON.stringify([
    mode.value,
    providerPreset.value,
    baseUrl.value.trim(),
    modelName.value.trim(),
    keyRevision.value,
  ]),
);

const isDirty = computed(
  () =>
    mode.value !== saved.value.mode ||
    providerPreset.value !== saved.value.provider_preset ||
    baseUrl.value.trim() !== (saved.value.base_url || "").trim() ||
    modelName.value.trim() !== (saved.value.model_name || "").trim() ||
    apiKeyInput.value.length > 0,
);

const showUntestedHint = computed(
  () => isDirty.value && testedSignature.value !== currentSignature.value,
);

const currentByokModelHint = computed(() => {
  if (providerPreset.value in BYOK_PRESETS) {
    return BYOK_PRESETS[providerPreset.value as LlmByokPreset].modelHint;
  }
  return "请输入模型名称";
});

function selectMode(next: LlmMode) {
  if (mode.value === next) return;
  if (mode.value === "byok" && next !== "byok") {
    apiKeyInput.value = "";
  }
  mode.value = next;
  testStatusText.value = "";
  testStatusKind.value = "";
  if (next === "byok") {
    const preset: LlmByokPreset =
      providerPreset.value in BYOK_PRESETS
        ? (providerPreset.value as LlmByokPreset)
        : "deepseek";
    providerPreset.value = preset;
    if (!baseUrl.value || baseUrl.value.startsWith("http://127.0.0.1")) {
      baseUrl.value = BYOK_PRESETS[preset].baseUrl;
    }
  } else if (next === "local_gateway") {
    const preset: LlmLocalPreset =
      providerPreset.value in LOCAL_GATEWAY_PRESETS
        ? (providerPreset.value as LlmLocalPreset)
        : "magpie";
    providerPreset.value = preset;
    if (!baseUrl.value || baseUrl.value.startsWith("https://")) {
      baseUrl.value = LOCAL_GATEWAY_PRESETS[preset].baseUrl;
    }
  }
}

function selectByokPreset(preset: LlmByokPreset) {
  providerPreset.value = preset;
  baseUrl.value = BYOK_PRESETS[preset].baseUrl;
  if (!modelName.value.trim() && preset !== "custom") {
    modelName.value = BYOK_PRESETS[preset].modelHint;
  }
}

function selectLocalPreset(preset: LlmLocalPreset) {
  providerPreset.value = preset;
  baseUrl.value = LOCAL_GATEWAY_PRESETS[preset].baseUrl;
}

function applyLoaded(data: LlmSettings) {
  loadedLlm.value = true;
  saved.value = data;
  mode.value = data.mode;
  providerPreset.value = data.provider_preset;
  baseUrl.value = data.base_url;
  modelName.value = data.model_name;
  apiKeyInput.value = "";
}

async function loadLlm() {
  loadedLlm.value = false;
  if (!isEffectiveOnline()) {
    loadingLlm.value = false;
    return;
  }
  const gen = getAuthSessionGen();
  loadingLlm.value = true;
  try {
    const res = await fetchLlmSettings();
    if (unmounted || getAuthSessionGen() !== gen) return;
    applyLoaded(res);
  } catch (err) {
    if (unmounted || isSessionStaleError(err) || getAuthSessionGen() !== gen) return;
    ElMessage.error(err instanceof Error ? err.message : "加载 AI 配置失败");
  } finally {
    if (!unmounted && getAuthSessionGen() === gen) {
      loadingLlm.value = false;
    }
  }
}

async function discoverServices() {
  abortGatewayRequests();
  const controller = new AbortController();
  gatewayController = controller;
  const gen = getAuthSessionGen();
  discovering.value = true;
  try {
    const results = await discoverLocalGateways({
      timeoutMs: 2500,
      signal: controller.signal,
    });
    if (unmounted || getAuthSessionGen() !== gen) return;
    discoveredList.value = results;
    const firstOk = results.find((r) => r.ok);
    if (firstOk) {
      providerPreset.value = firstOk.preset;
      baseUrl.value = firstOk.baseUrl;
      localModels.value = firstOk.models;
      if (!modelName.value.trim() && firstOk.models.length > 0) {
        modelName.value = firstOk.models[0];
      }
      ElMessage.success(`已发现本机服务：${LOCAL_GATEWAY_PRESETS[firstOk.preset].label}`);
    } else {
      ElMessage.info("未在本机常用端口发现运行中的网关服务");
    }
  } finally {
    if (gatewayController === controller) gatewayController = null;
    if (!unmounted && getAuthSessionGen() === gen) {
      discovering.value = false;
    }
  }
}

async function refreshLocalModels() {
  abortGatewayRequests();
  const controller = new AbortController();
  gatewayController = controller;
  const gen = getAuthSessionGen();
  fetchingModels.value = true;
  try {
    const preset =
      providerPreset.value in LOCAL_GATEWAY_PRESETS
        ? (providerPreset.value as LlmLocalPreset)
        : "magpie";
    const res = await fetchLocalGatewayModels(baseUrl.value, {
      preset,
      timeoutMs: 3000,
      signal: controller.signal,
    });
    if (unmounted || getAuthSessionGen() !== gen) return;
    baseUrl.value = res.baseUrl;
    localModels.value = res.models;
    if (!modelName.value.trim() && res.models.length > 0) {
      modelName.value = res.models[0];
    }
    ElMessage.success(`已获取 ${res.models.length} 个本机模型`);
  } catch (err) {
    if (unmounted || getAuthSessionGen() !== gen) return;
    const msg =
      err instanceof LocalGatewayError ? err.message : "刷新本机模型列表失败";
    ElMessage.error(msg);
  } finally {
    if (gatewayController === controller) gatewayController = null;
    if (!unmounted && getAuthSessionGen() === gen) {
      fetchingModels.value = false;
    }
  }
}

function validateByokKey(): boolean {
  if (mode.value === "byok" && !canReuseKey.value && !apiKeyInput.value.trim()) {
    ElMessage.warning("首次使用或更改服务地址后，请填写当前服务的 API 密钥。");
    return false;
  }
  if (mode.value === "byok" && apiKeyInput.value.length > 0 && apiKeyInput.value.trim() === "") {
    ElMessage.warning("API 密钥不能仅包含空白字符");
    return false;
  }
  return true;
}

async function runTest() {
  if (!online.value) {
    ElMessage.warning("联网后才可执行模型连通性测试");
    return;
  }
  if (!validateByokKey()) return;

  const gen = getAuthSessionGen();
  const sig = currentSignature.value;
  const testMode = mode.value;
  const testBaseUrl = baseUrl.value.trim();
  const testModelName = modelName.value.trim();
  const testPreset = providerPreset.value;
  testingLlm.value = true;
  testStatusText.value = "";
  testStatusKind.value = "";

  const payload: LlmTestPayload = { mode: testMode };
  if (testMode !== "mock") {
    payload.base_url = testBaseUrl;
    payload.model_name = testModelName;
  }
  if (testMode === "byok" && apiKeyInput.value.trim() !== "") {
    payload.api_key = apiKeyInput.value.trim();
  }

  try {
    const res = await testLlmSettings(payload);
    if (unmounted || getAuthSessionGen() !== gen) return;

    if (!res.ok) {
      const code = res.code || "UPSTREAM_UNREACHABLE";
      testStatusKind.value = "error";
      testStatusText.value = BACKEND_ERROR_MAP[code] || `连接测试失败 (${code})`;
      return;
    }

    if (testMode === "local_gateway" && res.client_check_required) {
      abortGatewayRequests();
      const controller = new AbortController();
      gatewayController = controller;
      const preset =
        testPreset in LOCAL_GATEWAY_PRESETS
          ? (testPreset as LlmLocalPreset)
          : "magpie";
      try {
        const localCheck = await testLocalGatewayConnection(
          testBaseUrl,
          testModelName,
          { preset, timeoutMs: 3000, signal: controller.signal },
        );
        if (unmounted || getAuthSessionGen() !== gen) return;
        localModels.value = localCheck.models;
        testedSignature.value = sig;
        testStatusKind.value = "ok";
        testStatusText.value = localCheck.matchedModel
          ? `本机网关测试通过（模型 ${localCheck.matchedModel} 就绪）`
          : `本机网关已连通，共发现 ${localCheck.models.length} 个模型`;
      } finally {
        if (gatewayController === controller) gatewayController = null;
      }
      return;
    }

    testedSignature.value = sig;
    testStatusKind.value = "ok";
    testStatusText.value = `连接测试通过（模型：${res.model || testModelName || "mock"}）`;
  } catch (err) {
    if (unmounted || isSessionStaleError(err) || getAuthSessionGen() !== gen) return;
    if (err instanceof LocalGatewayError) {
      testStatusKind.value = "error";
      testStatusText.value = err.message;
      return;
    }
    const code = (err as { code?: string })?.code;
    testStatusKind.value = "error";
    testStatusText.value =
      (code && BACKEND_ERROR_MAP[code]) ||
      (err instanceof Error ? err.message : "连接测试失败");
  } finally {
    if (!unmounted && getAuthSessionGen() === gen) {
      testingLlm.value = false;
    }
  }
}

async function saveLlm() {
  if (!online.value) {
    ElMessage.warning("离线模式下无法修改模型接入配置");
    return;
  }
  if (!validateByokKey()) return;

  if (mode.value === "byok") {
    if (!modelName.value.trim()) {
      ElMessage.warning("请填写模型名称");
      return;
    }
  }

  const gen = getAuthSessionGen();
  const uid = auth.user?.id ?? null;

  if (saved.value.mode === "byok" && saved.value.has_key && mode.value !== "byok") {
    try {
      await ElMessageBox.confirm(
        "切换离开 BYOK 模式将清除服务端已保存的 API 密钥密文，是否继续？",
        "确认切换模型模式",
        { confirmButtonText: "确认并清除密钥", cancelButtonText: "取消", type: "warning" },
      );
    } catch {
      return;
    }
    if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) {
      apiKeyInput.value = "";
      return;
    }
  }

  const payload: LlmPutPayload = {
    mode: mode.value,
    provider_preset: providerPreset.value,
    base_url: mode.value === "mock" ? "" : baseUrl.value.trim(),
    model_name: mode.value === "mock" ? "" : modelName.value.trim(),
  };
  if (mode.value === "byok" && apiKeyInput.value.trim() !== "") {
    payload.api_key = apiKeyInput.value.trim();
  }

  savingLlm.value = true;
  try {
    const updated = await saveLlmSettings(payload);
    if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) {
      apiKeyInput.value = "";
      return;
    }
    applyLoaded(updated);
    ElMessage.success("AI 模型配置已保存");
  } catch (err) {
    if (unmounted || isSessionStaleError(err) || getAuthSessionGen() !== gen || auth.user?.id !== uid) {
      apiKeyInput.value = "";
      return;
    }
    const code = (err as { code?: string })?.code;
    ElMessage.error(
      (code && BACKEND_ERROR_MAP[code]) ||
        (err instanceof Error ? err.message : "保存模型配置失败"),
    );
  } finally {
    if (!unmounted && getAuthSessionGen() === gen && auth.user?.id === uid) {
      savingLlm.value = false;
    }
  }
}

async function resetToDefaultMock() {
  if (!online.value) return;
  const gen = getAuthSessionGen();
  const uid = auth.user?.id ?? null;
  try {
    await ElMessageBox.confirm(
      "确定要删除已保存的外部或本机模型配置并恢复为内置演示模型吗？",
      "重置模型配置",
      { confirmButtonText: "确认重置", cancelButtonText: "取消", type: "warning" },
    );
  } catch {
    return;
  }
  if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) {
    apiKeyInput.value = "";
    return;
  }

  resettingLlm.value = true;
  try {
    await deleteLlmSettings();
    if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) {
      apiKeyInput.value = "";
      return;
    }
    apiKeyInput.value = "";
    loadedLlm.value = false;
    const fresh = await fetchLlmSettings();
    if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) {
      apiKeyInput.value = "";
      return;
    }
    applyLoaded(fresh);
    ElMessage.success("已重置为内置演示模式");
  } catch (err) {
    if (unmounted || isSessionStaleError(err) || getAuthSessionGen() !== gen || auth.user?.id !== uid) {
      apiKeyInput.value = "";
      return;
    }
    ElMessage.error(err instanceof Error ? err.message : "重置失败");
  } finally {
    if (!unmounted && getAuthSessionGen() === gen && auth.user?.id === uid) {
      resettingLlm.value = false;
    }
  }
}

async function saveQaPreferences() {
  if (!auth.user) return;
  savingQa.value = true;
  try {
    const res = await preferences.updatePreferences(
      {
        default_rag_scope: defaultRagScope.value,
      },
      {
        userId: auth.user.id,
        role: auth.user.role,
        authGen: getAuthSessionGen(),
      },
    );
    if (res.saved === "online") {
      ElMessage.success("问答偏好已保存");
    } else if (res.saved === "offline") {
      ElMessage.success("已保存到本地离线库，联网后自动同步");
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    savingQa.value = false;
  }
}

onMounted(() => {
  void loadLlm();
});
</script>

<template>
  <div class="settings-content">
    <section class="card settings-card">
      <header class="row-between">
        <div>
          <h2 class="tagline">模型接入模式</h2>
          <p class="caption">支持内置演示模型、自带远程 API 密钥（BYOK）或连接本机模型网关。</p>
        </div>
        <span class="tag tag-blue">
          {{ loadingLlm ? "读取中…" : !loadedLlm ? "配置未知" : saved.mode === "mock" ? "已保存 · 内置演示" : saved.mode === "byok" ? "已保存 · BYOK" : "已保存 · 本机网关" }}
        </span>
      </header>

      <p v-if="!online" class="notif-banner" role="status">
        离线模式：模型配置查看与保存需联网进行。
      </p>

      <p class="caption" v-if="mode === 'byok'">测试连接会向所选服务商发送测试请求。保存后，问答可能提交你的问题、相关上下文及检索到的资料片段。请先核对服务地址与隐私政策。</p>
      <p class="caption" v-else-if="mode === 'mock'">内置演示通过本地规则抽取内容，不调用外部生成服务。无需密钥即可检索和阅读资料。</p>
      <p class="caption" v-else>本机网关需要另行启动相应的模型服务。只有测试通过才能确认此刻可连接。</p>
      <button v-if="online && !loadingLlm && !loadedLlm" type="button" class="btn btn-secondary" @click="loadLlm">重新读取配置</button>
      <div class="settings-preset-grid" role="group" aria-label="模型接入模式">
        <button
          type="button"
          class="theme-card"
          :class="{ 'is-active': mode === 'mock' }"
          :aria-pressed="mode === 'mock'"
          @click="selectMode('mock')"
        >
          <span class="theme-text">
            <strong>内置演示模型</strong>
            <small>零配置离线确定性抽取回答</small>
          </span>
        </button>
        <button
          type="button"
          class="theme-card"
          :class="{ 'is-active': mode === 'byok' }"
          :aria-pressed="mode === 'byok'"
          @click="selectMode('byok')"
        >
          <span class="theme-text">
            <strong>自带密钥 (BYOK)</strong>
            <small>加密存储于服务端，支持兼容协议</small>
          </span>
        </button>
        <button
          type="button"
          class="theme-card"
          :class="{ 'is-active': mode === 'local_gateway' }"
          :aria-pressed="mode === 'local_gateway'"
          @click="selectMode('local_gateway')"
        >
          <span class="theme-text">
            <strong>本机网关</strong>
            <small>Magpie / Ollama / LM Studio 直连</small>
          </span>
        </button>
      </div>

      <!-- BYOK 配置区 -->
      <div v-if="mode === 'byok'" class="form-grid">
        <div class="field">
          <span>服务商预设</span>
          <div class="row">
            <button
              v-for="(cfg, key) in BYOK_PRESETS"
              :key="key"
              type="button"
              class="notif-tab"
              :class="{ 'is-active': providerPreset === key }"
              @click="selectByokPreset(key as LlmByokPreset)"
            >
              {{ cfg.label }}
            </button>
          </div>
        </div>

        <label class="field">
          <span>接口 Base URL（必须 HTTPS）</span>
          <input
            v-model="baseUrl"
            class="input"
            type="url"
            placeholder="https://api.deepseek.com/v1"
            :disabled="!online"
          />
        </label>

        <label class="field">
          <span>模型名称</span>
          <input
            v-model="modelName"
            class="input"
            type="text"
            :placeholder="currentByokModelHint"
            :disabled="!online"
          />
        </label>

        <label class="field">
          <span>
            API 密钥
            <template v-if="canReuseKey && saved.api_key_mask">
              （已保存：{{ saved.api_key_mask }}）
            </template>
          </span>
          <input
            v-model="apiKeyInput"
            class="input"
            type="password"
            autocomplete="new-password"
            spellcheck="false"
            :placeholder="canReuseKey ? '留空则继续使用已保存密钥' : '请输入 API Key'"
            :disabled="!online"
          />
          <span class="hint">密钥加密保存于本机服务。更改服务地址后需要重新填写。</span>
        </label>
      </div>

      <!-- 本机网关配置区 -->
      <div v-else-if="mode === 'local_gateway'" class="form-grid">
        <div class="field">
          <div class="row-between">
            <span>本机预设</span>
            <div class="row">
              <button
                type="button"
                class="btn btn-secondary btn-sm"
                :disabled="discovering"
                @click="discoverServices"
              >
                {{ discovering ? "探测中…" : "自动发现本机服务" }}
              </button>
              <button
                type="button"
                class="btn btn-secondary btn-sm"
                :disabled="fetchingModels"
                @click="refreshLocalModels"
              >
                {{ fetchingModels ? "读取中…" : "刷新模型列表" }}
              </button>
              <button
                v-if="discovering || fetchingModels"
                type="button"
                class="btn btn-quiet btn-sm"
                data-testid="cancel-local-gateway-probe"
                @click="abortGatewayRequests"
              >
                取消探测
              </button>
            </div>
          </div>
          <div class="row">
            <button
              v-for="(cfg, key) in LOCAL_GATEWAY_PRESETS"
              :key="key"
              type="button"
              class="notif-tab"
              :class="{ 'is-active': providerPreset === key }"
              @click="selectLocalPreset(key as LlmLocalPreset)"
            >
              {{ cfg.label }}
            </button>
          </div>
        </div>

        <label class="field">
          <span>本机环回地址（必须显式端口）</span>
          <input
            v-model="baseUrl"
            class="input"
            type="url"
            placeholder="http://127.0.0.1:11434/v1"
            :readonly="isDesktop"
          />
          <span v-if="isDesktop" class="hint" data-testid="desktop-gateway-bridge-hint">
            桌面客户端经由 Rust 受限环回网关访问上述固定预设（Magpie:3425 / Ollama:11434 / LM Studio:1234），无需配置浏览器 CORS，不接受任意外部地址。
          </span>
          <span v-else class="hint">若通过 HTTPS 页面直连 http://127.0.0.1 失败，请在本地网关允许 CORS 或改用本机 HTTP 访问。</span>
        </label>

        <label class="field">
          <span>模型名称</span>
          <input
            v-model="modelName"
            class="input"
            type="text"
            placeholder="例如 qwen2.5:7b"
          />
          <div v-if="localModels.length > 0" class="row" style="margin-top: 6px; flex-wrap: wrap;">
            <button
              v-for="m in localModels"
              :key="m"
              type="button"
              class="notif-tab"
              :class="{ 'is-active': modelName === m }"
              @click="modelName = m"
            >
              {{ m }}
            </button>
          </div>
        </label>

        <div v-if="discoveredList.length > 0" class="caption">
          探测结果：
          <span v-for="d in discoveredList" :key="d.preset" style="margin-right: 10px;">
            {{ d.preset }}: {{ d.ok ? `已就绪(${d.models.length})` : d.errorCode }}
          </span>
        </div>
      </div>

      <p v-if="showUntestedHint" class="caption">
        当前配置尚未测试，可直接保存或先点击「测试连接」。
      </p>
      <p
        v-if="testStatusText"
        :class="testStatusKind === 'error' ? 'field-error' : 'caption'"
        role="status"
      >
        {{ testStatusText }}
      </p>

      <div class="row">
        <button
          type="button"
          class="btn btn-secondary"
          :disabled="testingLlm || !online || loadingLlm || !loadedLlm"
          @click="runTest"
        >
          {{ testingLlm ? "测试中…" : "测试连接" }}
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="savingLlm || !online || loadingLlm || !loadedLlm"
          @click="saveLlm"
        >
          {{ savingLlm ? "保存中…" : "保存模型配置" }}
        </button>
        <button
          type="button"
          class="btn btn-quiet"
          :disabled="resettingLlm || !online || loadingLlm || !loadedLlm"
          @click="resetToDefaultMock"
        >
          {{ resettingLlm ? "重置中…" : "重置为默认模型" }}
        </button>
      </div>
    </section>

    <section class="card settings-card">
      <header class="row-between">
        <div>
          <h2 class="tagline">默认问答偏好</h2>
          <p class="caption">选择新问答的默认检索范围。</p>
        </div>
      </header>

      <form class="form-grid" @submit.prevent="saveQaPreferences">
        <div class="settings-grid-2">
          <label class="field">
            <span>默认知识检索范围</span>
            <select v-model="defaultRagScope" class="input">
              <option v-if="defaultRagScope === 'all'" value="all" disabled>沿用助手默认（校园资料）</option>
              <option value="campus">仅校园公开资料</option>
              <option value="personal">仅个人资料</option>
            </select>
          </label>
        </div>

        <div class="row">
          <button class="btn btn-primary" type="submit" :disabled="savingQa || defaultRagScope === 'all'">
            {{ savingQa ? "保存中…" : "保存问答偏好" }}
          </button>
        </div>
      </form>
    </section>
  </div>
</template>
