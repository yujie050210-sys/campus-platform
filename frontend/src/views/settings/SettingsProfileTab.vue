<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { fetchProfile, fetchSchools, patchProfile } from "../../api/settings";
import type { SchoolItem, SettingsProfile, SettingsProfilePatch, TargetTrackValue } from "../../api/types";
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

const username = ref(auth.user?.username ?? "");
const displayName = ref(auth.user?.display_name ?? "");
const department = ref(auth.user?.department ?? "");
const grade = ref(auth.user?.grade ?? "");
const major = ref("");
const graduationYear = ref("");
const targetTrack = ref<TargetTrackValue>("");
const schoolId = ref<number | null>(null);
const schoolName = ref<string | null>(null);
const schoolVerifiedType = ref("");
const schoolVerifiedLabel = computed(() => {
  if (schoolVerifiedType.value === "official") return "官方认证（official）";
  if (schoolVerifiedType.value === "self_selected") return "自主选择（self_selected）";
  return schoolVerifiedType.value || "未提供认证信息";
});

const schoolQuery = ref("");
const schools = ref<SchoolItem[]>([]);
const schoolLoading = ref(false);

let unmounted = false;
onBeforeUnmount(() => {
  unmounted = true;
});

function applyProfile(profile: SettingsProfile) {
  username.value = profile.username;
  displayName.value = profile.display_name;
  department.value = profile.department;
  grade.value = profile.grade;
  major.value = profile.major || "";
  graduationYear.value = profile.graduation_year != null ? String(profile.graduation_year) : "";
  targetTrack.value = profile.target_track ?? "";
  schoolId.value = profile.school_id;
  schoolName.value = profile.school_name;
  schoolVerifiedType.value = profile.school_verified_type || "";
}

async function searchSchools() {
  if (auth.isAdmin || !isEffectiveOnline()) return;
  const gen = getAuthSessionGen();
  schoolLoading.value = true;
  try {
    const res = await fetchSchools(schoolQuery.value.trim(), 20);
    if (unmounted || getAuthSessionGen() !== gen) return;
    schools.value = res.items;
  } catch {
    /* ignore transient search error */
  } finally {
    if (!unmounted && getAuthSessionGen() === gen) {
      schoolLoading.value = false;
    }
  }
}

function selectSchool(school: SchoolItem) {
  schoolId.value = school.id;
  schoolName.value = school.name;
}

async function loadProfile() {
  loading.value = true;
  offlineReadOnly.value = false;
  const gen = getAuthSessionGen();
  const uid = auth.user?.id ?? null;
  const isStudent = auth.user?.role === "student";
  const db = isStudent ? getActiveLocalDb() : null;
  const epoch = getRuntimeAuthEpoch();

  try {
    if (isEffectiveOnline()) {
      try {
        const profile = await fetchProfile();
        if (unmounted || getAuthSessionGen() !== gen) return;
        applyProfile(profile);
        if (
          isStudent &&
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

    // Student offline fallback: read cached snapshot read-only
    if (isStudent && db && getActiveOfflineUserId() === uid) {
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

  const patch: SettingsProfilePatch = auth.isAdmin
    ? {
        display_name: cleanName,
        department: department.value.trim(),
      }
    : {
        display_name: cleanName,
        department: department.value.trim(),
        grade: grade.value.trim(),
        major: major.value.trim(),
        graduation_year: parsedGradYear,
        target_track: targetTrack.value,
      };
  if (!auth.isAdmin && schoolId.value != null && Number.isInteger(schoolId.value)) {
    patch.school_id = schoolId.value;
  }

  const gen = getAuthSessionGen();
  const uid = auth.user?.id ?? null;
  const isStudent = auth.user?.role === "student";
  const db = isStudent ? getActiveLocalDb() : null;
  const epoch = getRuntimeAuthEpoch();

  saving.value = true;
  try {
    const updated = await patchProfile(patch);
    if (unmounted || getAuthSessionGen() !== gen) return;
    applyProfile(updated);
    if (auth.user) {
      auth.user = {
        ...auth.user,
        display_name: updated.display_name,
        department: updated.department,
        grade: updated.grade,
      };
    }
    if (
      isStudent &&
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
  if (!auth.isAdmin && isEffectiveOnline()) {
    void searchSchools();
  }
});
</script>

<template>
  <section class="card settings-card">
    <header class="row-between">
      <div>
        <h2 class="tagline">个人资料与所属学校</h2>
        <p class="caption">用于个性化课表校历匹配、毕业自查条件与赛道建议。</p>
      </div>
      <span class="tag tag-blue">{{ auth.isAdmin ? "管理员" : "学生" }}</span>
    </header>

    <p v-if="offlineReadOnly || !online" class="notif-banner" role="status">
      离线模式：个人资料仅支持只读查看，联网后可编辑并同步学校。
    </p>

    <p v-if="loading" class="caption">正在加载个人资料…</p>

    <form v-else class="form-grid" @submit.prevent="save">
      <div class="settings-grid-2">
        <label class="field">
          <span>账号</span>
          <input :value="username" class="input" type="text" disabled />
        </label>
        <label class="field">
          <span>学校认证类型</span>
          <input :value="schoolVerifiedLabel" class="input" type="text" readonly />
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
        <label v-if="!auth.isAdmin" class="field">
          <span>年级</span>
          <input
            v-model="grade"
            class="input"
            type="text"
            maxlength="16"
            :disabled="!online || offlineReadOnly"
          />
        </label>
        <label v-if="!auth.isAdmin" class="field">
          <span>专业</span>
          <input
            v-model="major"
            class="input"
            type="text"
            maxlength="64"
            :disabled="!online || offlineReadOnly"
          />
        </label>
        <label v-if="!auth.isAdmin" class="field">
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

      <label v-if="!auth.isAdmin" class="field">
        <span>目标成长赛道</span>
        <select
          v-model="targetTrack"
          class="input"
          :disabled="!online || offlineReadOnly"
        >
          <option value="">暂未选定</option>
          <option value="kaoyan">考研升学</option>
          <option value="competition">学科竞赛</option>
          <option value="cert">证书考证</option>
        </select>
      </label>

      <div class="field">
        <span>所属高校（当前：{{ schoolName || "未绑定学校" }}）</span>
        <template v-if="!auth.isAdmin">
          <div class="row">
            <input
              v-model="schoolQuery"
              class="input"
              type="text"
              placeholder="输入学校名称关键字搜索"
              :disabled="!online || offlineReadOnly"
            />
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              :disabled="!online || offlineReadOnly || schoolLoading"
              @click="searchSchools"
            >
              {{ schoolLoading ? "搜索中…" : "搜索学校" }}
            </button>
          </div>
          <div v-if="schools.length > 0 && online && !offlineReadOnly" class="school-picker">
            <button
              v-for="item in schools"
              :key="item.id"
              type="button"
              class="notif-tab"
              :class="{ 'is-active': schoolId === item.id }"
              @click="selectSchool(item)"
            >
              {{ item.name }}（{{ item.city }}）
            </button>
          </div>
        </template>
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

<style scoped>
.school-picker {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
</style>
