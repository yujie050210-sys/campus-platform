<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { ApiError, getActiveApiOrigin, getDesktopApiMismatchReason, getDesktopApiStatus } from "../../api/client";
import {
  getDesktopRuntimeConfig,
  getDesktopUpdateStatus,
  isTauriRuntime,
  type DesktopRuntimeConfig,
  type DesktopUpdateStatus,
} from "../../api/desktop";
import { useAuth } from "../../stores/auth";
import { version } from "../../../package.json";

const auth = useAuth();
const isDesktop = computed(() => isTauriRuntime());
const runtimeConfig = ref<DesktopRuntimeConfig | null>(auth.desktopRuntimeConfig);
const updateStatus = ref<DesktopUpdateStatus | null>(null);
const resettingDemo = ref(false);

async function resetDemoWorkspace() {
  if (!auth.canDemoReset || resettingDemo.value) return;
  try {
    await ElMessageBox.confirm(
      "重置示例库将清除当前示例修改并恢复初始合成语料（不会影响个人库）。确认继续？",
      "重置示例工作区",
      { confirmButtonText: "确认重置", cancelButtonText: "取消", type: "warning" },
    );
  } catch {
    return;
  }
  resettingDemo.value = true;
  try {
    const res = await auth.resetDemoWorkspace();
    ElMessage.success(
      res.replayed
        ? `示例库重置已完成（幂等回放 · 代次 v${res.generation}）`
        : `示例库已重置（代次 v${res.generation}）`,
    );
  } catch (err) {
    if (err instanceof ApiError && err.code === "WORKSPACE_BUSY") {
      ElMessage.warning("示例库正忙，请稍后重试（将自动沿用同幂等键）");
    } else {
      ElMessage.error(err instanceof Error ? err.message : "重置示例失败");
    }
  } finally {
    resettingDemo.value = false;
  }
}

const runtimeLabel = computed(() =>
  isDesktop.value
    ? "桌面客户端（Tauri 2 薄壳 · 静态前端 + 本地离线缓存）"
    : "Web 浏览器 · 本地离线缓存",
);

const apiBaseDisplay = computed(() => {
  if (!isDesktop.value) return "同源相对路径（/api/v1）";
  const status = getDesktopApiStatus();
  if (status === "origin_mismatch") {
    return `地址不一致（已隔离：${getDesktopApiMismatchReason() || "编译期 Origin 冲突"}）`;
  }
  if (status === "unconfigured") {
    return "未配置服务器（本地优先模式，零出站请求）";
  }
  const origin = getActiveApiOrigin() || runtimeConfig.value?.api_origin || "";
  if (!origin) return "未配置服务器";
  if (runtimeConfig.value?.acceptance_build) {
    return `${origin} · 本地验收构建（非发布版）`;
  }
  if (runtimeConfig.value?.mode === "development") {
    return `${origin} · 开发联调模式`;
  }
  return origin;
});

const shortcutDisplay = computed(() => {
  const cfg = runtimeConfig.value;
  if (!cfg) return "Alt + Space（等待检测）";
  return cfg.shortcut_registered
    ? `${cfg.global_shortcut}（已注册，随时呼出 AI 助手）`
    : `${cfg.global_shortcut}（冲突降级，未阻断启动）`;
});

const updateDisplay = computed(() => {
  const st = updateStatus.value;
  if (!st) return "未启用（自动更新接口为只读占位）";
  return `未启用（${st.status} · v${st.current_version}）`;
});

onMounted(async () => {
  if (!isDesktop.value) return;
  try {
    if (!runtimeConfig.value) {
      runtimeConfig.value = await getDesktopRuntimeConfig();
    }
  } catch {
    /* ignore */
  }
  try {
    updateStatus.value = await getDesktopUpdateStatus();
  } catch {
    /* ignore */
  }
});
</script>

<template>
  <section class="card settings-card">
    <header class="row-between">
      <div>
        <h2 class="tagline">关于 {{ auth.appName }}</h2>
        <p class="caption">为重庆文理学院学生提供课程安排、校园地图与资料检索。</p>
      </div>
      <span class="tag tag-blue">前端 v{{ version }}</span>
    </header>

    <dl class="about-list">
      <div class="about-row">
        <dt>当前运行环境</dt>
        <dd data-testid="about-runtime-label">{{ runtimeLabel }}</dd>
      </div>
      <div class="about-row">
        <dt>服务器地址（API Base）</dt>
        <dd data-testid="about-api-base">{{ apiBaseDisplay }}</dd>
      </div>
      <div v-if="isDesktop" class="about-row">
        <dt>桌面全局快捷键</dt>
        <dd data-testid="about-shortcut-status">{{ shortcutDisplay }}</dd>
      </div>
      <div v-if="isDesktop" class="about-row">
        <dt>自动更新状态</dt>
        <dd data-testid="about-update-status">{{ updateDisplay }}</dd>
      </div>
      <div class="about-row">
        <dt>学校</dt>
        <dd>{{ auth.school }}</dd>
      </div>
      <div class="about-row">
        <dt>当前工作区模式</dt>
        <dd>{{ auth.isDemo ? "独立示例工作区" : "本机工作区" }}</dd>
      </div>
      <div class="about-row">
        <dt>后端默认模型</dt>
        <dd>{{ auth.provider }}（{{ auth.generationModel.model }}）</dd>
      </div>
      <div class="about-row">
        <dt>检索嵌入模型</dt>
        <dd>{{ auth.embeddingModel.model }} · {{ auth.embeddingModel.dimension }} 维</dd>
      </div>
      <div class="about-row">
        <dt>全局命令面板</dt>
        <dd><kbd class="kbd">Ctrl + K</kbd> / <kbd class="kbd">⌘ + K</kbd></dd>
      </div>
    </dl>

    <section v-if="isDesktop" aria-labelledby="about-desktop-migration-heading">
      <h3 id="about-desktop-migration-heading">桌面端存储与安全说明</h3>
      <p class="caption">
        桌面端采用固定静态源 <code>http://tauri.localhost</code>，会话令牌仅保存于 Windows Credential Manager（卸载时自动清理）；升级自旧版内嵌本地服务时，旧动态端口浏览器缓存不会迁移，请保留原工作区并按部署与恢复手册核对数据。
      </p>
    </section>

    <section aria-labelledby="about-import-heading">
      <h3 id="about-import-heading">课表与成绩导入指引</h3>
      <p class="caption">课表导入：在「学期与课表」下载模板，填写后核对周次与地点再确认。课表不支持 PDF。</p>
      <p class="caption">成绩导入：在「学期与课表」选择「导入成绩」，核对课程、学分与分数。仅部分带文本表格的成绩 PDF 可解析，暂不支持扫描件。</p>
    </section>

    <section aria-labelledby="about-ai-heading">
      <h3 id="about-ai-heading">AI 三模式与隐私边界</h3>
      <p class="caption">Mock：内置确定性演示回答，不调用商业模型。离线资料检索仍受本地缓存范围限制。</p>
      <p class="caption">BYOK：使用你提供的服务商密钥，由服务端加密保存；请求会将所需问题与上下文发送给所选服务商，请先确认其隐私政策。密钥明文不会写入本地缓存。</p>
      <p class="caption">本机网关（local_gateway）：桌面端经由 Rust 受限环回网关连接固定预设（Magpie / Ollama / LM Studio）；在线校园问答走分体检索票据核验，离线仅在内存展示临时回答且不入同步队列。</p>
      <p class="caption">本页帮助内容保存在客户端，完全离线可读。设备与本机服务重新连接后可同步修改。清理工作区前请阅读「数据与隐私」中的范围说明。</p>
    </section>

    <details>
      <summary>开源许可与第三方来源</summary>
      <p>项目源代码采用 MIT 许可，版权归 YU（2026）所有。完整条款见仓库 LICENSE。</p>
      <p>界面使用 Vue、Pinia、Vue Router、Element Plus 与 Lucide 图标，三维场景由 Three.js 渲染，离线存储使用 Dexie，文档阅读使用 PDF.js。依赖的版本和许可见 THIRD_PARTY_NOTICES.md。</p>
      <p>校园场景基于红河、星湖 Blender 工程。地图数据 © <a class="text-link" href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap contributors</a>（ODbL）。模型、地图和学校资料的授权范围单独核对，详见 ASSET_LICENSES.md。</p>
    </details>
    <details>
      <summary>独立示例工作区</summary>
      <p>仅在需要体验合成资料时使用。先关闭当前服务，在 backend 目录运行下方命令。示例库和日常使用的数据分开保存。</p>
      <pre>python -m app.cli serve --demo</pre>
      <p>退出时停止示例服务，再运行 <code>python -m app.cli serve</code>。仅在示例库内可重置示例。</p>
    </details>
    <div class="row wrap">
      <RouterLink to="/onboarding" class="btn btn-secondary btn-sm">使用指南</RouterLink>
      <button
        v-if="auth.canDemoReset"
        type="button"
        class="btn btn-quiet btn-sm"
        :disabled="resettingDemo"
        data-testid="settings-demo-reset-btn"
        @click="resetDemoWorkspace"
      >
        {{ resettingDemo ? "正在重置示例…" : "重置示例库" }}
      </button>
    </div>
  </section>
</template>

<style scoped>
.about-list {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.about-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--v4-rule-light);
  font-size: 13.5px;
}
.about-row dt {
  color: var(--v4-ink-muted);
}
.about-row dd {
  margin: 0;
  font-weight: 500;
}
</style>
