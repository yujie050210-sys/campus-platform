<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { X } from "lucide-vue-next";
import { patchProfile } from "../api/settings";
import type { SettingsProfilePatch } from "../api/types";
import { getActiveLocalDb, getActiveOfflineUserId, getRuntimeAuthEpoch } from "../offline/db";
import { getAuthSessionGen, isOnlineRef, isSessionStaleError } from "../offline/network";
import { saveSnapshot } from "../offline/repository";
import { useAuth } from "../stores/auth";

const props = defineProps<{
  open: boolean;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "saved"): void;
}>();

const auth = useAuth();
const online = computed(() => isOnlineRef.value);

const displayName = ref("");
const department = ref("");
const grade = ref("");
const major = ref("");
const graduationYear = ref("");
const saving = ref(false);
const errorMsg = ref("");

const GRADE_PRESETS = ["2022级", "2023级", "2024级", "2025级"];

const schoolName = computed(() => auth.profile?.school_name || auth.user?.school_name || auth.school);
const avatarInitial = computed(() => (displayName.value || auth.user?.display_name || "同").slice(0, 1));

function syncFromStore() {
  displayName.value = auth.profile?.display_name ?? auth.user?.display_name ?? "";
  department.value = auth.profile?.department ?? auth.user?.department ?? "";
  grade.value = auth.profile?.grade ?? auth.user?.grade ?? "";
  major.value = auth.profile?.major ?? auth.user?.major ?? "";
  const gy = auth.profile?.graduation_year ?? auth.user?.graduation_year ?? null;
  graduationYear.value = gy != null ? String(gy) : "";
  errorMsg.value = "";
}

const drawerEl = ref<HTMLElement | null>(null);
const closeEl = ref<HTMLButtonElement | null>(null);
let opener: HTMLElement | null = null;

watch(
  () => props.open,
  (isOpen, wasOpen) => {
    if (isOpen) syncFromStore();
    if (isOpen && !wasOpen) {
      // 05：打开后焦点进入抽屉；记下触发控件，关闭时归还。
      opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      void nextTick(() => closeEl.value?.focus({ preventScroll: true }));
    } else if (!isOpen && wasOpen) {
      const target = opener;
      opener = null;
      const active = document.activeElement;
      // 用户已把焦点移到别处时尊重当前焦点。
      const shouldReturn =
        !active || active === document.body || drawerEl.value?.contains(active) === true;
      if (shouldReturn) {
        void nextTick(() => {
          if (target?.isConnected) target.focus({ preventScroll: true });
        });
      }
    }
  },
  { immediate: true },
);

async function submit() {
  errorMsg.value = "";
  if (!online.value) {
    errorMsg.value = "离线模式下无法修改本地画像，请联网后重试。";
    return;
  }
  const cleanName = displayName.value.trim();
  if (!cleanName) {
    errorMsg.value = "显示名称不能为空。";
    return;
  }
  let parsedGradYear: number | null = null;
  const rawGrad = graduationYear.value.trim();
  if (rawGrad !== "") {
    const n = Number(rawGrad);
    if (!Number.isInteger(n) || n < 1900 || n > 2100) {
      errorMsg.value = "预计毕业年份需为 1900–2100 的整数。";
      return;
    }
    parsedGradYear = n;
  }

  // Golf §3 PATCH /settings/profile 白名单：仅发送 5 个可编辑字段，school 只读
  const patch: SettingsProfilePatch = {
    display_name: cleanName,
    department: department.value.trim(),
    grade: grade.value.trim(),
    major: major.value.trim(),
    graduation_year: parsedGradYear,
  };

  const gen = getAuthSessionGen();
  const uid = auth.user?.id ?? null;
  const db = getActiveLocalDb();
  const epoch = getRuntimeAuthEpoch();

  saving.value = true;
  try {
    const updated = await patchProfile(patch);
    if (getAuthSessionGen() !== gen) return;
    auth.applyProfileUpdate(updated);
    if (
      uid != null &&
      db &&
      getActiveLocalDb() === db &&
      getActiveOfflineUserId() === uid &&
      getRuntimeAuthEpoch() === epoch
    ) {
      await saveSnapshot(db, "settings:profile", updated, uid, epoch).catch(() => {});
    }
    ElMessage.success("本地画像已更新");
    emit("saved");
    emit("close");
  } catch (err) {
    if (isSessionStaleError(err) || getAuthSessionGen() !== gen) return;
    errorMsg.value = err instanceof Error ? err.message : "保存失败，请稍后重试。";
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <Teleport to="body">
    <Transition name="m-drawer">
    <div
      v-if="open"
      class="profile-backdrop"
      data-testid="profile-drawer-backdrop"
      @click.self="emit('close')"
    >
      <aside
        ref="drawerEl"
        class="profile-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="编辑本地画像"
        data-testid="profile-drawer"
      >
        <header class="profile-drawer__head">
          <div class="profile-drawer__identity">
            <span class="profile-drawer__avatar">{{ avatarInitial }}</span>
            <div>
              <h2>本地画像</h2>
              <p class="caption">切换院系或年级后，将自动刷新适用校规与检索缓存。</p>
            </div>
          </div>
          <button
            type="button"
            class="profile-drawer__close"
            aria-label="关闭画像面板"
            @click="emit('close')"
          >
            <X :size="16" />
          </button>
        </header>

        <p v-if="!online" class="profile-banner" role="status">
          当前处于离线模式，画像信息仅供只读查看。
        </p>
        <p v-if="errorMsg" class="profile-error" role="alert" data-testid="profile-drawer-error">
          {{ errorMsg }}
        </p>

        <form class="profile-form" @submit.prevent="submit">
          <label class="field">
            <span>所属学校（只读，由实例配置决定）</span>
            <input
              :value="schoolName"
              class="input"
              type="text"
              readonly
              data-testid="profile-school-readonly"
            />
          </label>

          <label class="field">
            <span>显示名称</span>
            <input
              v-model="displayName"
              class="input"
              type="text"
              maxlength="64"
              placeholder="例如 同学"
              :disabled="!online || saving"
              data-testid="profile-display-name"
            />
          </label>

          <label class="field">
            <span>院系</span>
            <input
              v-model="department"
              class="input"
              type="text"
              maxlength="64"
              placeholder="例如 人工智能学院"
              :disabled="!online || saving"
              data-testid="profile-department"
            />
          </label>

          <div class="field">
            <label for="profile-grade-input">年级（决定适用校规版本）</label>
            <input
              id="profile-grade-input"
              v-model="grade"
              class="input"
              type="text"
              maxlength="16"
              placeholder="例如 2023级"
              :disabled="!online || saving"
              data-testid="profile-grade"
            />
            <div class="grade-chips">
              <button
                v-for="preset in GRADE_PRESETS"
                :key="preset"
                type="button"
                class="grade-chip"
                :class="{ 'is-active': grade === preset }"
                :disabled="!online || saving"
                @click="grade = preset"
              >
                {{ preset }}
              </button>
            </div>
          </div>

          <div class="profile-grid-2">
            <label class="field">
              <span>专业（可选）</span>
              <input
                v-model="major"
                class="input"
                type="text"
                maxlength="64"
                placeholder="例如 软件工程"
                :disabled="!online || saving"
                data-testid="profile-major"
              />
            </label>
            <label class="field">
              <span>预计毕业年份（可选）</span>
              <input
                v-model="graduationYear"
                class="input"
                type="number"
                min="1900"
                max="2100"
                placeholder="例如 2027"
                :disabled="!online || saving"
                data-testid="profile-graduation-year"
              />
            </label>
          </div>

          <footer class="profile-drawer__foot">
            <RouterLink class="text-link" to="/settings/profile" @click="emit('close')">
              前往完整设置
            </RouterLink>
            <div class="row">
              <button type="button" class="btn btn-quiet btn-sm" @click="emit('close')">取消</button>
              <button
                type="submit"
                class="btn btn-primary btn-sm"
                :disabled="saving || !online"
                data-testid="profile-save-btn"
              >
                {{ saving ? "保存中…" : "保存画像" }}
              </button>
            </div>
          </footer>
        </form>
      </aside>
    </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.profile-backdrop {
  position: fixed;
  inset: 0;
  z-index: 80;
  background: var(--scrim);
  display: flex;
  justify-content: flex-end;
}

.profile-drawer {
  position: relative;
  width: min(420px, 94vw);
  height: 100%;
  background: var(--card-solid);
  border-left: 1px solid var(--line-2);
  padding: 22px 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
  overflow-y: auto;
}

.profile-drawer__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.profile-drawer__identity {
  display: flex;
  align-items: center;
  gap: 12px;
}

.profile-drawer__avatar {
  width: 46px;
  height: 46px;
  border-radius: 50%;
  flex: none;
  display: grid;
  place-items: center;
  font-size: 18px;
  font-weight: 700;
  color: var(--btn-ink);
  background: var(--btn);
}

.profile-drawer__identity h2 {
  font-size: 17px;
  font-weight: 700;
  color: var(--ink);
}

.profile-drawer__close {
  width: 32px;
  height: 32px;
  border-radius: var(--r-sm);
  border: 1px solid var(--line);
  background: var(--well);
  color: var(--ink-2);
  display: grid;
  place-items: center;
}

.profile-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.profile-grid-2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.grade-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}

.grade-chip {
  height: 26px;
  padding: 0 10px;
  border-radius: var(--r-pill);
  border: 1px solid var(--line-2);
  background: var(--well);
  color: var(--ink-2);
  font-size: 12px;
}

.grade-chip.is-active {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--accent-ink);
  font-weight: 600;
}

.profile-banner {
  padding: 9px 12px;
  border-radius: var(--r-sm);
  background: var(--color-warning-bg);
  color: var(--color-warning);
  font-size: 12px;
}

.profile-error {
  padding: 9px 12px;
  border-radius: var(--r-sm);
  background: var(--color-danger-bg);
  color: var(--color-danger);
  font-size: 12px;
}

.profile-drawer__foot {
  margin-top: 8px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
</style>
