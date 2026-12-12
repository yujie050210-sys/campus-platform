<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { changePassword, fetchSessions, revokeSession } from "../../api/settings";
import type { AuthSessionItem } from "../../api/types";
import {
  getAuthSessionGen,
  isEffectiveOnline,
  isOnlineRef,
  isSessionStaleError,
} from "../../offline/network";
import { useAuth } from "../../stores/auth";
import PrivacyPage from "../PrivacyPage.vue";

const route = useRoute();
const router = useRouter();
const auth = useAuth();
const online = computed(() => isOnlineRef.value);

const oldPassword = ref("");
const newPassword = ref("");
const confirmPassword = ref("");
const errors = ref<Record<string, string>>({});
const formError = ref("");
const busyPwd = ref(false);

const sessions = ref<AuthSessionItem[]>([]);
const loadingSessions = ref(false);
const revokingId = ref<number | null>(null);

let unmounted = false;
onBeforeUnmount(() => {
  unmounted = true;
  oldPassword.value = "";
  newPassword.value = "";
  confirmPassword.value = "";
});

async function submitPassword() {
  if (!online.value) {
    ElMessage.warning("修改密码需要联网操作");
    return;
  }
  errors.value = {};
  formError.value = "";
  if (!oldPassword.value) errors.value.old = "请输入原密码";
  if (newPassword.value.length < 8) errors.value.next = "新密码至少 8 位";
  if (newPassword.value !== confirmPassword.value) {
    errors.value.confirm = "两次输入的新密码不一致";
  }
  if (Object.keys(errors.value).length) return;

  const gen = getAuthSessionGen();
  busyPwd.value = true;
  try {
    await changePassword(oldPassword.value, newPassword.value);
    if (unmounted || getAuthSessionGen() !== gen) return;
    oldPassword.value = "";
    newPassword.value = "";
    confirmPassword.value = "";
    auth.reset();
    ElMessage.success("密码已修改，请重新登录");
    await router.replace("/login");
  } catch (err) {
    if (unmounted || isSessionStaleError(err) || getAuthSessionGen() !== gen) return;
    formError.value = err instanceof Error ? err.message : "修改密码失败";
  } finally {
    if (!unmounted) busyPwd.value = false;
  }
}

async function loadSessions() {
  if (!isEffectiveOnline()) return;
  const gen = getAuthSessionGen();
  loadingSessions.value = true;
  try {
    const res = await fetchSessions();
    if (unmounted || getAuthSessionGen() !== gen) return;
    sessions.value = res.items;
  } catch {
    /* ignore transient session list failure */
  } finally {
    if (!unmounted && getAuthSessionGen() === gen) {
      loadingSessions.value = false;
    }
  }
}

async function handleRevokeSession(item: AuthSessionItem) {
  if (!online.value) return;
  const gen = getAuthSessionGen();
  const uid = auth.user?.id ?? null;
  if (item.is_current) {
    try {
      await ElMessageBox.confirm(
        "确定要退出当前设备会话吗？退出后需重新登录。",
        "退出当前会话",
        { confirmButtonText: "确认退出", cancelButtonText: "取消", type: "warning" },
      );
    } catch {
      return;
    }
    if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) return;
  }
  revokingId.value = item.id;
  try {
    await revokeSession(item.id);
    if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) return;
    if (item.is_current) {
      auth.reset();
      ElMessage.success("已退出当前会话，请重新登录");
      await router.replace("/login");
      return;
    }
    sessions.value = sessions.value.filter((s) => s.id !== item.id);
    ElMessage.success("已撤销该设备会话");
    void loadSessions();
  } catch (err) {
    if (unmounted || isSessionStaleError(err) || getAuthSessionGen() !== gen || auth.user?.id !== uid) return;
    ElMessage.error(err instanceof Error ? err.message : "撤销会话失败");
  } finally {
    if (!unmounted && getAuthSessionGen() === gen && auth.user?.id === uid) {
      revokingId.value = null;
    }
  }
}

onMounted(async () => {
  void loadSessions();
  const section = route.query.section;
  if (auth.isStudent && section === "privacy") {
    await nextTick();
    document.getElementById("privacy")?.scrollIntoView?.({ behavior: "smooth" });
  } else if (section === "password") {
    await nextTick();
    document.getElementById("password")?.scrollIntoView?.({ behavior: "smooth" });
  }
});
</script>

<template>
  <div class="settings-content">
    <p v-if="!online" class="notif-banner" role="status">
      离线模式：修改密码、会话管理与隐私导出/清理均需联网操作。
    </p>

    <form id="password" class="card settings-card" @submit.prevent="submitPassword">
      <header class="row-between">
        <div>
          <h2 class="tagline">修改登录密码</h2>
          <p class="caption">修改成功后将撤销所有设备上的既有会话，需要使用新密码重新登录。</p>
        </div>
      </header>

      <div class="form-grid">
        <label class="field">
          <span>原密码</span>
          <input
            v-model="oldPassword"
            class="input"
            type="password"
            autocomplete="current-password"
            :disabled="!online"
          />
          <span v-if="errors.old" class="field-error">{{ errors.old }}</span>
        </label>
        <label class="field">
          <span>新密码</span>
          <input
            v-model="newPassword"
            class="input"
            type="password"
            autocomplete="new-password"
            :disabled="!online"
          />
          <span v-if="errors.next" class="field-error">{{ errors.next }}</span>
          <span v-else class="hint">至少 8 位，建议同时包含字母与数字。</span>
        </label>
        <label class="field">
          <span>确认新密码</span>
          <input
            v-model="confirmPassword"
            class="input"
            type="password"
            autocomplete="new-password"
            :disabled="!online"
          />
          <span v-if="errors.confirm" class="field-error">{{ errors.confirm }}</span>
        </label>
      </div>

      <p v-if="formError" class="field-error">{{ formError }}</p>

      <div class="row">
        <button class="btn btn-primary" type="submit" :disabled="busyPwd || !online">
          {{ busyPwd ? "提交中…" : "保存新密码" }}
        </button>
      </div>
    </form>

    <section class="card settings-card">
      <header class="row-between">
        <div>
          <h2 class="tagline">活跃设备与登录会话</h2>
          <p class="caption">可查看当前账号的活跃登录设备并按需远程下线。</p>
        </div>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          :disabled="!online || loadingSessions"
          @click="loadSessions"
        >
          刷新列表
        </button>
      </header>

      <p v-if="loadingSessions" class="caption">加载中…</p>
      <p v-else-if="sessions.length === 0" class="caption">暂无活跃会话记录。</p>
      <div v-else class="session-list">
        <div v-for="s in sessions" :key="s.id" class="session-row">
          <div class="session-info">
            <div class="row">
              <strong>{{ s.user_agent || "未知浏览器 / 客户端" }}</strong>
              <span v-if="s.is_current" class="tag tag-blue">当前设备</span>
            </div>
            <div class="caption">
              IP: {{ s.ip_hint || "-" }} · 登录于 {{ s.created_at.slice(0, 16) }} · 过期 {{ s.expires_at.slice(0, 16) }}
            </div>
          </div>
          <button
            type="button"
            class="btn btn-quiet btn-sm"
            :disabled="!online || revokingId === s.id"
            @click="handleRevokeSession(s)"
          >
            {{ revokingId === s.id ? "处理中…" : s.is_current ? "退出当前" : "下线" }}
          </button>
        </div>
      </div>
    </section>

    <section v-if="auth.isStudent" id="privacy" aria-label="隐私与个人数据管理">
      <PrivacyPage :embedded="true" />
    </section>
  </div>
</template>

<style scoped>
.session-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.session-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--v4-rule-light);
}
.session-info {
  min-width: 0;
}
</style>
