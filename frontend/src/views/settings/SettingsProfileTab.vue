<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { fetchProfile, patchProfile } from "../../api/settings";
import type { SettingsProfile, SettingsProfilePatch } from "../../api/types";
import {
  getActiveLocalDb,
  getActiveOfflineUserId,
  getRuntimeAuthEpoch,
} from "../../offline/db";
import {
  getAuthSessionGen,
  isEffectiveOnline,
  isNetworkError,
  isOnlineRef,
  isSessionStaleError,
} from "../../offline/network";
import { getSnapshot, saveSnapshot } from "../../offline/repository";
import { useAuth } from "../../stores/auth";

const PROFILE_SNAPSHOT_KEY = "settings:profile";

const auth = useAuth();
const online = computed(() => isOnlineRef.value);

const loading = ref(true);
const saving = ref(false);
const offlineReadOnly = ref(false);

const displayName = ref(auth.user?.display_name ?? "");
const department = ref(auth.user?.department ?? "");
const grade = ref(auth.user?.grade ?? "");
const major = ref(auth.profile?.major ?? auth.user?.major ?? "");
const graduationYear = ref(
  auth.profile?.graduation_year != null ? String(auth.profile.graduation_year) : "",
);
const schoolName = ref<string | null>(auth.profile?.school_name ?? auth.school ?? null);

let unmounted = false;
onBeforeUnmount(() => {
  unmounted = true;
});

function applyProfile(profile: SettingsProfile) {
  displayName.value = profile.display_name;
  department.value = profile.department;
  grade.value = profile.grade;
  major.value = profile.major || "";
  graduationYear.value = profile.graduation_year != null ? String(profile.graduation_year) : "";
  schoolName.value = profile.school_name || auth.school || null;
}

async function loadProfile() {
  loading.value = true;
  offlineReadOnly.value = false;
  const gen = getAuthSessionGen();
  const uid = auth.user?.id ?? null;
  const db = getActiveLocalDb();
  const epoch = getRuntimeAuthEpoch();

  try {
    if (isEffectiveOnline()) {
      try {
        const profile = await fetchProfile();
        if (unmounted || getAuthSessionGen() !== gen) return;
        applyProfile(profile);
        if (
          uid != null &&
          db &&
          getActiveLocalDb() === db &&
          getActiveOfflineUserId() === uid &&
          getRuntimeAuthEpoch() === epoch
        ) {
          await saveSnapshot(db, PROFILE_SNAPSHOT_KEY, profile, uid, epoch).catch(() => {});
        }
        return;
      } catch (err) {
        if (unmounted || isSessionStaleError(err) || getAuthSessionGen() !== gen) return;
        if (!isNetworkError(err)) {
          ElMessage.error(err instanceof Error ? err.message : "加载个人资料失败");
          return;
        }
      }
    }

    // Offline fallback: read cached snapshot read-only
    if (db && getActiveOfflineUserId() === uid) {
      offlineReadOnly.value = true;
      const snap = await getSnapshot<SettingsProfile>(db, PROFILE_SNAPSHOT_KEY).catch(() => null);
      if (unmounted || getAuthSessionGen() !== gen) return;
      if (snap?.data) {
        applyProfile(snap.data);
      }
    }
  } finally {
    if (!unmounted && getAuthSessionGen() === gen) {
      loading.value = false;
    }
  }
}

async function save() {
  if (!online.value || offlineReadOnly.value) {
    ElMessage.warning("离线模式下无法修改个人资料，请联网后重试");
    return;
  }
  const cleanName = displayName.value.trim();
  if (!cleanName) {
    ElMessage.warning("显示名称不能为空");
    return;
  }

  let parsedGradYear: number | null = null;
  const gradRaw = graduationYear.value.trim();
  if (gradRaw !== "") {
    const n = Number(gradRaw);
    if (!Number.isInteger(n) || n < 1900 || n > 2100) {
      ElMessage.warning("毕业年份需为 1900–2100 的整数");
      return;
    }
    parsedGradYear = n;
  }

  // Golf §3 白名单：仅发送 display_name/department/grade/major/graduation_year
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
    if (unmounted || getAuthSessionGen() !== gen) return;
    applyProfile(updated);
    auth.applyProfileUpdate(updated);
    if (
      uid != null &&
      db &&
      getActiveLocalDb() === db &&
      getActiveOfflineUserId() === uid &&
      getRuntimeAuthEpoch() === epoch
    ) {
      await saveSnapshot(db, PROFILE_SNAPSHOT_KEY, updated, uid, epoch).catch(() => {});
    }
    ElMessage.success("个人资料已更新");
  } catch (err) {
    if (unmounted || isSessionStaleError(err) || getAuthSessionGen() !== gen) return;
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    if (!unmounted && getAuthSessionGen() === gen) {
      saving.value = false;
    }
  }
}

onMounted(() => {
  void loadProfile();
});
</script>

<template>
  <section class="card settings-card">
    <header class="row-between">
      <div>
        <h2 class="tagline">本地画像与学籍信息</h2>
        <p class="caption">院系与年级用于匹配适用校规版本与毕业自查条件；学校由当前实例配置决定。</p>
      </div>
      <span class="tag tag-blue">{{ auth.isDemo ? "示例工作区" : "本机工作区" }}</span>
    </header>

    <p v-if="offlineReadOnly || !online" class="notif-banner" role="status">
      离线模式：个人资料仅支持只读查看，联网后可编辑保存。
    </p>

    <p v-if="loading" class="caption">正在加载个人资料…</p>

    <form v-else class="form-grid" @submit.prevent="save">
      <div class="settings-grid-2">
        <label class="field">
          <span>所属学校（实例配置）</span>
          <input :value="schoolName || auth.school" class="input" type="text" readonly />
        </label>
        <label class="field">
          <span>显示名称</span>
          <input
            v-model="displayName"
            class="input"
            type="text"
            maxlength="64"
            :disabled="!online || offlineReadOnly"
          />
        </label>
        <label class="field">
          <span>院系</span>
          <input
            v-model="department"
            class="input"
            type="text"
            maxlength="64"
            :disabled="!online || offlineReadOnly"
          />
        </label>
        <label class="field">
          <span>年级</span>
          <input
            v-model="grade"
            class="input"
            type="text"
            maxlength="16"
            placeholder="例如 2023级"
            :disabled="!online || offlineReadOnly"
          />
        </label>
        <label class="field">
          <span>专业</span>
          <input
            v-model="major"
            class="input"
            type="text"
            maxlength="64"
            :disabled="!online || offlineReadOnly"
          />
        </label>
        <label class="field">
          <span>预计毕业年份</span>
          <input
            v-model="graduationYear"
            class="input"
            type="number"
            min="1900"
            max="2100"
            placeholder="例如 2027"
            :disabled="!online || offlineReadOnly"
          />
        </label>
      </div>

      <div class="row">
        <button
          class="btn btn-primary"
          type="submit"
          :disabled="saving || !online || offlineReadOnly"
        >
          {{ saving ? "保存中…" : "保存个人资料" }}
        </button>
      </div>
    </form>
  </section>
</template>
