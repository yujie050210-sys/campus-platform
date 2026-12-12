<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { ArrowRight, Eye, EyeOff, GraduationCap, Lock, User } from "lucide-vue-next";
import { useAuth } from "../stores/auth";
import { ApiError } from "../api/client";
import { countPendingOpsForUser, hasIndexedDB } from "../offline/db";
import { isOnlineRef, readLastUser } from "../offline/network";

const auth = useAuth();
const router = useRouter();
const route = useRoute();
const expiredNotice = ref("");
const desktopServerUnavailable = computed(
  () =>
    auth.desktopApiStatus === "unconfigured" ||
    auth.desktopApiStatus === "origin_mismatch",
);
const desktopServerNotice = computed(() => {
  if (auth.desktopApiStatus === "origin_mismatch") {
    return (
      auth.desktopApiMismatchReason ||
      "前后端编译期服务器地址不一致，已进入安全隔离模式（零出站请求），请使用统一构建入口重新打包。"
    );
  }
  if (auth.desktopApiStatus === "unconfigured") {
    return "当前为未配置服务器的本地优先桌面版本，不会连接默认本地端口；请使用已配置远端服务器的安装包登录。";
  }
  return "";
});

async function refreshExpiredNotice() {
  const reason = route.query.reason;
  if (reason === "admin_offline") {
    expiredNotice.value = "管理端需要联网使用，请联网后重新登录";
    return;
  }
  if (reason === "expired") {
    const last = readLastUser();
    let count = 0;
    if (last && hasIndexedDB()) {
      count = await countPendingOpsForUser(last.id);
    }
    expiredNotice.value =
      count > 0
        ? `登录已过期，重新登录原账号后将继续同步 ${count} 条本地修改`
        : "登录已过期，请重新登录";
    return;
  }
  expiredNotice.value = "";
}

onMounted(() => {
  void refreshExpiredNotice();
});

/** B06-02：同一张卡片内切换登录/注册，登录流程与原有行为保持不变。 */
const mode = ref<"login" | "register">("login");
const isRegister = computed(() => mode.value === "register");

const username = ref("");
const password = ref("");
const showPassword = ref(false);
const fieldError = ref("");
const formError = ref("");

const registerUsername = ref("");
const registerPassword = ref("");
const registerConfirm = ref("");
const registerDisplayName = ref("");

// 与后端 B06-02 §2.2/§2.3 保持一致；后端仍是唯一权威。
const USERNAME_RE = /^[A-Za-z0-9_-]+$/;
const RESERVED_USERNAMES = ["admin", "administrator", "root", "system", "support", "official", "管理员"];
const WEAK_PASSWORDS = ["password", "12345678", "123456789", "qwerty123", "abc123456", "admin123456", "student123456"];

const demoAccounts = [
  { label: "学生 2023", username: "2023001" },
  { label: "学生 2024", username: "2024002" },
  { label: "管理员", username: "admin" },
];

function normalize(value: string): string {
  return value.trim().toLowerCase();
}

function redirectTarget(): string {
  const redirect = typeof route.query.redirect === "string" ? route.query.redirect : "";
  if (redirect && redirect.startsWith("/")) return redirect;
  return auth.isAdmin ? "/admin/overview" : "/today";
}

async function submit() {
  fieldError.value = "";
  formError.value = "";
  if (!username.value.trim() || !password.value) {
    fieldError.value = "请输入账号和密码";
    return;
  }
  try {
    await auth.login(username.value.trim(), password.value);
    router.replace(redirectTarget());
  } catch (error) {
    formError.value = (error as ApiError).message || "登录失败";
  }
}

function validateRegistration(name: string, secret: string, confirm: string): string {
  if (name.length < 3 || name.length > 32) return "用户名需为 3–32 位";
  if (RESERVED_USERNAMES.includes(normalize(name))) return "该用户名不可用，请更换";
  if (!USERNAME_RE.test(name)) return "用户名只能包含字母、数字、下划线或连字符";
  if (secret.length < 8 || secret.length > 128) return "密码长度需为 8–128 位";
  if (!/[A-Za-z]/.test(secret) || !/\d/.test(secret)) return "密码需同时包含字母和数字";
  if (normalize(secret) === normalize(name)) return "密码不能与用户名相同";
  if (WEAK_PASSWORDS.includes(secret.toLowerCase())) return "该密码过于常见，请更换";
  if (secret !== confirm) return "两次输入的密码不一致";
  return "";
}

function registerErrorMessage(error: ApiError): string {
  if (error.code === "USERNAME_TAKEN") return "该用户名已被使用";
  if (error.code === "RATE_LIMITED" || error.status === 429) return "操作过于频繁，请稍后再试";
  if (error.code === "WEAK_PASSWORD" || error.code === "INVALID_USERNAME" || error.code === "USERNAME_RESERVED") {
    return error.message || "注册信息不符合要求";
  }
  return error.message || "注册失败，请稍后重试";
}

async function submitRegister() {
  fieldError.value = "";
  formError.value = "";
  const name = registerUsername.value;
  const secret = registerPassword.value;
  if (!name || !secret) {
    fieldError.value = "请输入用户名和密码";
    return;
  }
  const problem = validateRegistration(name, secret, registerConfirm.value);
  if (problem) {
    fieldError.value = problem;
    return;
  }
  try {
    await auth.register(name, secret, registerDisplayName.value.trim());
    router.replace(redirectTarget());
  } catch (error) {
    formError.value = registerErrorMessage(error as ApiError);
  }
}

function switchMode(next: "login" | "register") {
  mode.value = next;
  fieldError.value = "";
  formError.value = "";
  if (next === "login") {
    registerPassword.value = "";
    registerConfirm.value = "";
  } else {
    password.value = "";
  }
}

function fill(name: string) {
  if (mode.value !== "login") switchMode("login");
  username.value = name;
  password.value = name === "admin" ? "admin123456" : "student123456";
  fieldError.value = "";
  formError.value = "";
  ElMessage.info(`已填入演示账号 ${name}`);
}

function forgot() {
  ElMessage.info("演示环境暂未开放自助找回，请联系管理员重置密码。");
}
</script>

<template>
  <div class="login">
    <main class="login__card">
      <!-- 平台品牌 -->
      <header class="login__brand">
        <span class="login__mark">
          <GraduationCap :size="18" />
        </span>
        <span class="login__brandtext">
          <strong>校园知识</strong>
          <small>学习服务平台 · CAMPUS KNOWLEDGE</small>
        </span>
      </header>

      <!-- 登录/注册标头 -->
      <section class="login__head">
        <div class="login__micro">
          <span class="login__micro-en">{{ isRegister ? "SIGN UP" : "SIGN IN" }}</span>
          <i />
          <span class="login__micro-station">站台 03 · 内测通道</span>
        </div>
        <h1 data-page-title>{{ isRegister ? "注册" : "登录" }}</h1>
        <p class="login__desc">
          {{ isRegister ? "创建学生账号，注册成功后自动登录。" : "使用学校内测账号登录，进入今日学习。" }}
        </p>
      </section>

      <!-- 登录表单 -->
      <form v-if="!isRegister" class="login__form" novalidate @submit.prevent="submit">
        <div class="login__field">
          <div class="login__label">
            <span>账号</span>
            <i />
          </div>
          <label class="login__control" :class="{ 'is-error': Boolean(fieldError) }">
            <User :size="15" class="login__control-icon" />
            <input
              v-model="username"
              name="username"
              autocomplete="username"
              placeholder="学号或管理员账号"
              :aria-invalid="Boolean(fieldError)"
            />
          </label>
        </div>

        <div class="login__field">
          <div class="login__label">
            <span>密码</span>
            <i />
            <button class="login__forgot" type="button" @click="forgot">忘记密码？</button>
          </div>
          <label class="login__control">
            <Lock :size="15" class="login__control-icon" />
            <input
              v-model="password"
              :type="showPassword ? 'text' : 'password'"
              name="password"
              autocomplete="current-password"
              placeholder="请输入登录密码"
            />
            <button
              class="login__peek"
              type="button"
              :aria-label="showPassword ? '隐藏密码' : '显示密码'"
              @click="showPassword = !showPassword"
            >
              <component :is="showPassword ? EyeOff : Eye" :size="15" />
            </button>
          </label>
        </div>

        <p v-if="desktopServerNotice" class="login__error" role="alert" data-testid="desktop-api-notice">{{ desktopServerNotice }}</p>
        <p v-if="expiredNotice" class="login__error" role="status">{{ expiredNotice }}</p>
        <p v-if="!isOnlineRef" class="login__error" role="status">当前处于离线状态，登录与注册需要联网使用</p>
        <p v-if="fieldError" class="login__error" role="alert">{{ fieldError }}</p>
        <p v-if="formError" class="login__error" role="alert">{{ formError }}</p>

        <button class="login__submit" type="submit" :disabled="auth.loading || desktopServerUnavailable">
          <span>{{ auth.loading ? "登录中…" : "登录" }}</span>
          <ArrowRight :size="14" />
        </button>
      </form>

      <!-- 注册表单 -->
      <form v-else class="login__form" novalidate @submit.prevent="submitRegister">
        <div class="login__field">
          <div class="login__label">
            <span>用户名</span>
            <i />
            <span class="login__hint">3–32 位字母/数字/_/-</span>
          </div>
          <label class="login__control" :class="{ 'is-error': Boolean(fieldError) }">
            <User :size="15" class="login__control-icon" />
            <input
              v-model="registerUsername"
              name="username"
              autocomplete="username"
              placeholder="请输入用户名"
              :aria-invalid="Boolean(fieldError)"
            />
          </label>
        </div>

        <div class="login__field">
          <div class="login__label">
            <span>显示名（可选）</span>
            <i />
          </div>
          <label class="login__control">
            <User :size="15" class="login__control-icon" />
            <input
              v-model="registerDisplayName"
              name="display_name"
              autocomplete="nickname"
              placeholder="留空则使用用户名"
            />
          </label>
        </div>

        <div class="login__field">
          <div class="login__label">
            <span>密码</span>
            <i />
            <span class="login__hint">8–128 位，须含字母和数字</span>
          </div>
          <label class="login__control">
            <Lock :size="15" class="login__control-icon" />
            <input
              v-model="registerPassword"
              :type="showPassword ? 'text' : 'password'"
              name="password"
              autocomplete="new-password"
              placeholder="请输入登录密码"
            />
            <button
              class="login__peek"
              type="button"
              :aria-label="showPassword ? '隐藏密码' : '显示密码'"
              @click="showPassword = !showPassword"
            >
              <component :is="showPassword ? EyeOff : Eye" :size="15" />
            </button>
          </label>
        </div>

        <div class="login__field">
          <div class="login__label">
            <span>确认密码</span>
            <i />
          </div>
          <label class="login__control">
            <Lock :size="15" class="login__control-icon" />
            <input
              v-model="registerConfirm"
              :type="showPassword ? 'text' : 'password'"
              name="confirm_password"
              autocomplete="new-password"
              placeholder="请再次输入密码"
            />
          </label>
        </div>

        <p v-if="desktopServerNotice" class="login__error" role="alert" data-testid="desktop-api-notice">{{ desktopServerNotice }}</p>
        <p v-if="expiredNotice" class="login__error" role="status">{{ expiredNotice }}</p>
        <p v-if="!isOnlineRef" class="login__error" role="status">当前处于离线状态，登录与注册需要联网使用</p>
        <p v-if="fieldError" class="login__error" role="alert">{{ fieldError }}</p>
        <p v-if="formError" class="login__error" role="alert">{{ formError }}</p>

        <button class="login__submit" type="submit" :disabled="auth.loading || desktopServerUnavailable">
          <span>{{ auth.loading ? "注册中…" : "注册并登录" }}</span>
          <ArrowRight :size="14" />
        </button>
      </form>

      <p v-if="isRegister" class="login__switch">
        已有账号？<button type="button" class="login__switch-btn" @click="switchMode('login')">返回登录</button>
      </p>
      <p v-else class="login__switch">
        还没有账号？<button type="button" class="login__switch-btn" @click="switchMode('register')">注册新账号</button>
      </p>

      <!-- 演示账号（仅演示模式） -->
      <section v-if="auth.demoMode" class="login__demo">
        <div class="login__demo-head">
          <span>演示账号（仅演示模式）</span>
          <i />
          <span class="login__demo-en">ONE-TAP FILL</span>
        </div>
        <div class="login__chips">
          <button
            v-for="account in demoAccounts"
            :key="account.username"
            type="button"
            class="login__chip"
            @click="fill(account.username)"
          >
            {{ account.label }}
          </button>
        </div>
      </section>

      <!-- 底部说明 -->
      <footer class="login__note">
        <i />
        <p>毕业设计演示环境，数据均为合成；不代表重庆文理学院官方系统。</p>
      </footer>
    </main>

    <footer class="login__footer">
      <span>重庆文理学院 · 校园知识</span>
      <i />
      <span class="login__footer-en">STATION 03 · TIMETABLE V4</span>
    </footer>
  </div>
</template>

<style scoped>
.login {
  position: relative;
  min-height: calc(100vh - var(--desktop-titlebar-h, 0px));
  padding: 40px 24px 64px;
  display: flex;
  align-items: center;
  justify-content: center;
}

/* ============ 登录卡 ============ */
.login__card {
  width: 100%;
  max-width: 420px;
  display: flex;
  flex-direction: column;
  gap: 20px;
  padding: 34px 32px;
  border-radius: 22px;
  border: 0.8px solid var(--login-card-stroke);
  background:
    radial-gradient(190% 130% at 6% 2%, var(--login-card-sheen) 0%, var(--login-card-mid) 48%, var(--login-card-end) 100%),
    var(--login-card-base);
  box-shadow: var(--login-card-shadow);
  --login-card-base: rgba(255, 255, 255, 0.40);
  --login-card-sheen: rgba(255, 255, 255, 0.72);
  --login-card-mid: rgba(255, 255, 255, 0.26);
  --login-card-end: rgba(255, 255, 255, 0);
  --login-card-stroke: rgba(255, 255, 255, 0.84);
  --login-card-shadow: 0 10px 28px rgba(43, 82, 117, 0.08);
}

:root[data-theme="dark"] .login__card {
  --login-card-base: rgba(255, 255, 255, 0.02);
  --login-card-sheen: rgba(255, 255, 255, 0.05);
  --login-card-mid: rgba(255, 255, 255, 0);
  --login-card-end: rgba(255, 255, 255, 0);
  --login-card-stroke: rgba(255, 255, 255, 0.16);
  --login-card-shadow: 0 10px 28px rgba(0, 0, 0, 0.40);
}

/* ============ 品牌 ============ */
.login__brand {
  display: flex;
  align-items: center;
  gap: 11px;
  min-height: 36px;
}

.login__mark {
  width: 36px;
  height: 36px;
  flex: 0 0 36px;
  border-radius: 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--v4-accent);
  background: radial-gradient(140% 120% at 10% 5%, rgba(255, 255, 255, 0.94) 0%, rgba(234, 244, 254, 0.66) 100%);
  border: 0.8px solid rgba(255, 255, 255, 0.78);
  box-shadow: 0 4px 10px rgba(43, 82, 117, 0.12);
}

:root[data-theme="dark"] .login__mark {
  background: radial-gradient(140% 120% at 10% 5%, rgba(255, 255, 255, 0.08) 0%, rgba(255, 255, 255, 0.02) 100%);
  border-color: rgba(255, 255, 255, 0.16);
}

.login__brandtext {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.login__brandtext strong {
  font-size: 13px;
  font-weight: 700;
  line-height: 1.4;
  color: var(--v4-ink);
  letter-spacing: 0.01em;
}

.login__brandtext small {
  font-size: 9px;
  line-height: 1.3;
  color: var(--v4-ink-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* ============ 标头 ============ */
.login__head {
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.login__micro {
  display: flex;
  align-items: center;
  gap: 7px;
  height: 12px;
}

.login__micro-en {
  font-family: var(--font-mono);
  font-size: 8px;
  font-weight: 700;
  letter-spacing: 0.18em;
  color: var(--v4-accent);
}

.login__micro i {
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: var(--v4-accent);
  opacity: 0.6;
}

.login__micro-station {
  font-size: 8.5px;
  color: var(--v4-ink-faint);
}

.login__head h1 {
  font-family: var(--font-display);
  font-size: 28px;
  font-weight: 700;
  line-height: 1.2;
  letter-spacing: -0.4px;
  color: var(--v4-ink);
  outline: none;
}

.login__desc {
  font-size: 11px;
  line-height: 1.6;
  color: var(--v4-ink-muted);
}

/* ============ 表单 ============ */
.login__form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.login__field {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.login__label {
  display: flex;
  align-items: center;
  gap: 8px;
  height: 14px;
}

.login__label > span {
  font-size: 9.5px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--v4-ink-soft);
  white-space: nowrap;
}

.login__label > i {
  flex: 1;
  height: 1px;
  background: var(--v4-rule-light);
}

.login__forgot {
  border: 0;
  background: transparent;
  padding: 0;
  font-size: 9px;
  color: var(--v4-accent);
  white-space: nowrap;
}

.login__forgot:hover {
  color: var(--v4-accent-deep);
}

.login__control {
  height: 44px;
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 0 12px;
  border-radius: 11px;
  border: 1px solid var(--login-control-stroke);
  background: var(--login-control-bg);
  box-shadow: var(--login-control-shadow);
  transition:
    border-color var(--dur-fast) var(--ease-standard),
    box-shadow var(--dur-fast) var(--ease-standard);
  --login-control-bg: rgba(255, 255, 255, 0.65);
  --login-control-stroke: rgba(255, 255, 255, 0.95);
  --login-control-shadow: 0 3px 8px rgba(43, 82, 117, 0.08);
}

:root[data-theme="dark"] .login__control {
  --login-control-bg: rgba(255, 255, 255, 0.055);
  --login-control-stroke: rgba(255, 255, 255, 0.16);
  --login-control-shadow: 0 3px 8px rgba(0, 0, 0, 0.28);
}

.login__control:focus-within {
  border-color: var(--v4-accent-line);
  box-shadow: 0 0 0 3px rgba(47, 114, 200, 0.12);
}

.login__control.is-error {
  border-color: rgba(180, 71, 63, 0.55);
}

.login__control-icon {
  flex: 0 0 15px;
  color: var(--v4-ink-faint);
}

.login__control input {
  flex: 1;
  min-width: 0;
  height: 100%;
  border: 0;
  background: transparent;
  padding: 0;
  font-family: inherit;
  font-size: 11px;
  color: var(--v4-ink);
  outline: none;
}

.login__control input::placeholder {
  color: var(--v4-ink-faint);
}

.login__peek {
  width: 24px;
  height: 24px;
  flex: 0 0 24px;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--v4-ink-faint);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0;
}

.login__peek:hover {
  background: rgba(47, 114, 200, 0.08);
  color: var(--v4-ink);
}

.login__error {
  font-size: 10px;
  line-height: 1.5;
  color: var(--color-danger);
  background: var(--color-danger-bg);
  border-radius: 8px;
  padding: 6px 9px;
}

.login__submit {
  height: 44px;
  width: 100%;
  margin-top: 8px;
  border-radius: 99px;
  border: 0.8px solid rgba(255, 255, 255, 0.8);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: #fff;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.05em;
  background-image: linear-gradient(135deg, #5c97d8 0%, #2f72c8 100%);
  box-shadow: 0 5px 12px rgba(47, 114, 200, 0.30);
  transition:
    filter var(--dur-fast) var(--ease-standard),
    transform var(--dur-fast) var(--ease-standard);
}

.login__submit:hover:not(:disabled) {
  filter: brightness(1.04);
}

.login__submit:active:not(:disabled) {
  transform: scale(var(--press-scale));
}

.login__submit:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

:root[data-theme="dark"] .login__submit {
  background-image: linear-gradient(135deg, #3d7cd8 0%, #2a63b8 100%);
  border-color: rgba(255, 255, 255, 0.18);
  box-shadow: 0 5px 12px rgba(47, 114, 200, 0.35);
}

.login__hint {
  font-size: 8.5px;
  color: var(--v4-ink-faint);
  white-space: nowrap;
}

.login__switch {
  margin-top: -6px;
  text-align: center;
  font-size: 10px;
  color: var(--v4-ink-muted);
}

.login__switch-btn {
  border: 0;
  background: transparent;
  padding: 0;
  font-size: 10px;
  font-weight: 600;
  color: var(--v4-accent);
}

.login__switch-btn:hover {
  color: var(--v4-accent-deep);
}

/* ============ 演示账号 ============ */
.login__demo {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.login__demo-head {
  display: flex;
  align-items: center;
  gap: 7px;
  height: 13px;
}

.login__demo-head > span:first-child {
  font-size: 9px;
  font-weight: 500;
  color: var(--v4-ink-soft);
  white-space: nowrap;
}

.login__demo-head > i {
  flex: 1;
  height: 1px;
  background: var(--v4-rule-light);
}

.login__demo-en {
  font-family: var(--font-mono);
  font-size: 7.5px;
  font-weight: 700;
  letter-spacing: 0.14em;
  color: var(--v4-ink-faint);
  white-space: nowrap;
}

.login__chips {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}

.login__chip {
  height: 32px;
  border-radius: 9px;
  border: 0.8px solid var(--login-chip-stroke);
  background: var(--login-chip-bg);
  color: var(--v4-ink-soft);
  font-size: 10px;
  font-weight: 500;
  white-space: nowrap;
  --login-chip-bg: rgba(255, 255, 255, 0.40);
  --login-chip-stroke: rgba(255, 255, 255, 0.80);
  transition:
    border-color var(--dur-fast) var(--ease-standard),
    background-color var(--dur-fast) var(--ease-standard),
    color var(--dur-fast) var(--ease-standard);
}

:root[data-theme="dark"] .login__chip {
  --login-chip-bg: rgba(255, 255, 255, 0.02);
  --login-chip-stroke: rgba(255, 255, 255, 0.18);
}

.login__chip:hover {
  border-color: var(--v4-accent-line);
  background: var(--v4-accent-soft);
  color: var(--v4-accent);
}

/* ============ 底部说明 / 页脚 ============ */
.login__note {
  display: flex;
  flex-direction: column;
  gap: 11px;
}

.login__note > i {
  height: 1px;
  background: var(--v4-rule-light);
}

.login__note p {
  font-size: 8.5px;
  line-height: 1.7;
  color: var(--v4-ink-faint);
}

.login__footer {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 24px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  font-size: 8.5px;
  font-weight: 500;
  letter-spacing: 0.04em;
  color: var(--v4-ink-faint);
}

.login__footer i {
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: var(--v4-ink-faint);
  opacity: 0.7;
}

.login__footer-en {
  font-family: var(--font-mono);
  font-size: 7.5px;
  font-weight: 600;
  letter-spacing: 0.12em;
}

@media (max-width: 520px) {
  .login {
    padding: 24px 16px 72px;
  }

  .login__card {
    padding: 26px 22px;
    border-radius: 18px;
  }

  .login__chips {
    gap: 6px;
  }

  .login__chip {
    font-size: 9.5px;
  }
}
</style>
