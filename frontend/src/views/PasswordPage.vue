<script setup lang="ts">
import { ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { Check, Moon, Sun } from "lucide-vue-next";
import PageHeader from "../components/PageHeader.vue";
import { api, ApiError } from "../api/client";
import { useTheme } from "../stores/theme";

const router = useRouter();
const theme = useTheme();

const oldPassword = ref("");
const newPassword = ref("");
const confirmPassword = ref("");
const errors = ref<Record<string, string>>({});
const busy = ref(false);
const formError = ref("");

function choose(next: "light" | "dark") {
  theme.setTheme(next);
  ElMessage.success(next === "dark" ? "已切换为暗色主题" : "已切换为亮色主题");
}

async function submit() {
  errors.value = {};
  formError.value = "";
  if (!oldPassword.value) errors.value.old = "请输入原密码";
  if (newPassword.value.length < 8) errors.value.next = "新密码至少 8 位";
  if (newPassword.value !== confirmPassword.value) errors.value.confirm = "两次输入的新密码不一致";
  if (Object.keys(errors.value).length) return;

  busy.value = true;
  try {
    await api("/auth/password", {
      method: "PATCH",
      body: { old_password: oldPassword.value, new_password: newPassword.value },
    });
    ElMessage.success("密码已修改，请重新登录");
    router.replace("/login");
  } catch (err) {
    formError.value = (err as ApiError).message;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="page">
    <div class="settings">
      <PageHeader
        title="设置"
        subtitle="外观与账号安全。主题偏好保存在本机，退出登录后登录页会沿用同一主题。"
      />

      <!-- 外观 -->
      <section class="card setting">
        <header class="setting__head">
          <div>
            <h2 class="tagline">外观</h2>
            <p class="caption">切换立即生效，并写入本机偏好；未选择过时默认亮色。</p>
          </div>
          <span class="tag tag-blue">{{ theme.resolved.value === "dark" ? "暗色" : "亮色" }}</span>
        </header>

        <div class="theme-grid" role="radiogroup" aria-label="主题">
          <button
            class="theme-card"
            :class="{ 'is-active': theme.resolved.value === 'light' }"
            type="button"
            role="radio"
            :aria-checked="theme.resolved.value === 'light'"
            @click="choose('light')"
          >
            <span class="theme-preview theme-preview--light" aria-hidden="true">
              <i /><i /><i />
            </span>
            <span class="theme-text">
              <strong>亮色</strong>
              <small>白蓝柔光 · STATION DAY</small>
            </span>
            <Check v-if="theme.resolved.value === 'light'" :size="14" class="theme-check" />
            <Sun v-else :size="14" class="theme-icon" />
          </button>

          <button
            class="theme-card"
            :class="{ 'is-active': theme.resolved.value === 'dark' }"
            type="button"
            role="radio"
            :aria-checked="theme.resolved.value === 'dark'"
            @click="choose('dark')"
          >
            <span class="theme-preview theme-preview--dark" aria-hidden="true">
              <i /><i /><i />
            </span>
            <span class="theme-text">
              <strong>暗色</strong>
              <small>深空玻璃 · STATION NIGHT</small>
            </span>
            <Check v-if="theme.resolved.value === 'dark'" :size="14" class="theme-check" />
            <Moon v-else :size="14" class="theme-icon" />
          </button>
        </div>

        <p class="fine-print">主题只影响界面配色；退出登录、重新打开应用后会保持上次选择。</p>
      </section>

      <!-- 账号安全 -->
      <form class="card setting" @submit.prevent="submit">
        <header class="setting__head">
          <div>
            <h2 class="tagline">账号安全</h2>
            <p class="caption">修改后所有旧会话都会失效，需要重新登录。</p>
          </div>
        </header>

        <div class="form-grid">
          <label class="field">
            <span>原密码</span>
            <input v-model="oldPassword" class="input" type="password" autocomplete="current-password" />
            <span v-if="errors.old" class="field-error">{{ errors.old }}</span>
          </label>
          <label class="field">
            <span>新密码</span>
            <input v-model="newPassword" class="input" type="password" autocomplete="new-password" />
            <span v-if="errors.next" class="field-error">{{ errors.next }}</span>
            <span v-else class="hint">至少 8 位，建议同时包含字母与数字。</span>
          </label>
          <label class="field">
            <span>确认新密码</span>
            <input v-model="confirmPassword" class="input" type="password" autocomplete="new-password" />
            <span v-if="errors.confirm" class="field-error">{{ errors.confirm }}</span>
          </label>
        </div>

        <p v-if="formError" class="field-error">{{ formError }}</p>

        <div class="row">
          <button class="btn btn-primary" type="submit" :disabled="busy">
            {{ busy ? "提交中…" : "保存新密码" }}
          </button>
          <button class="btn btn-quiet" type="button" @click="router.back()">取消</button>
        </div>
      </form>
    </div>
  </div>
</template>

<style scoped>
.settings {
  width: 100%;
  max-width: 640px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.setting {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px 20px;
}

.setting__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.setting__head .tagline {
  margin-bottom: 3px;
}

.theme-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.theme-card {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid var(--v4-glass-stroke);
  background: rgba(255, 255, 255, 0.38);
  text-align: left;
  color: var(--v4-ink);
  transition:
    border-color var(--dur-fast) var(--ease-standard),
    background-color var(--dur-fast) var(--ease-standard),
    box-shadow var(--dur-fast) var(--ease-standard);
}

.theme-card:hover {
  border-color: var(--v4-accent-line);
  background: rgba(255, 255, 255, 0.58);
}

.theme-card.is-active {
  border-color: var(--v4-accent-line);
  background: var(--v4-accent-soft);
  box-shadow: 0 6px 16px rgba(47, 114, 200, 0.12);
}

:root[data-theme="dark"] .theme-card {
  background: rgba(255, 255, 255, 0.04);
  border-color: rgba(255, 255, 255, 0.12);
}

:root[data-theme="dark"] .theme-card:hover {
  background: rgba(255, 255, 255, 0.07);
}

:root[data-theme="dark"] .theme-card.is-active {
  background: var(--v4-accent-soft);
  border-color: var(--v4-accent-line);
}

.theme-preview {
  width: 44px;
  height: 30px;
  flex: 0 0 44px;
  border-radius: 8px;
  padding: 5px 6px;
  display: flex;
  flex-direction: column;
  gap: 3px;
  border: 1px solid rgba(255, 255, 255, 0.7);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.6);
}

.theme-preview i {
  display: block;
  height: 3px;
  border-radius: 2px;
}

.theme-preview i:nth-child(1) {
  width: 60%;
}

.theme-preview i:nth-child(2) {
  width: 100%;
}

.theme-preview i:nth-child(3) {
  width: 78%;
}

.theme-preview--light {
  background: linear-gradient(160deg, #eaf4fe 0%, #cfe2f2 100%);
}

.theme-preview--light i {
  background: rgba(32, 54, 75, 0.24);
}

.theme-preview--dark {
  background: linear-gradient(160deg, #1c3a56 0%, #081726 100%);
  border-color: rgba(255, 255, 255, 0.18);
}

.theme-preview--dark i {
  background: rgba(255, 255, 255, 0.34);
}

.theme-text {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.theme-text strong {
  font-size: 12px;
  font-weight: 600;
  color: var(--v4-ink);
}

.theme-text small {
  font-size: 8.5px;
  letter-spacing: 0.04em;
  color: var(--v4-ink-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.theme-check {
  flex: 0 0 auto;
  color: var(--v4-accent);
}

.theme-icon {
  flex: 0 0 auto;
  color: var(--v4-ink-faint);
}

.form-grid {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

@media (max-width: 640px) {
  .theme-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
