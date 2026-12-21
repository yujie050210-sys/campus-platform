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
type Filters = Pick<SettingsProfile, "department" | "grade">;

function filtersOnly({ department, grade }: Filters): Filters {
  return { department, grade };
}

const auth = useAuth();
const online = computed(() => isOnlineRef.value);

const loading = ref(true);
const saving = ref(false);
const offlineReadOnly = ref(false);

const department = ref(auth.user?.department ?? "");
const grade = ref(auth.user?.grade ?? "");
let unmounted = false;
onBeforeUnmount(() => {
  unmounted = true;
});

function applyProfile(profile: Filters) {
  department.value = profile.department || "";
  grade.value = profile.grade || "";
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
        if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) return;
        applyProfile(profile);
        if (
          uid != null &&
          db &&
          getActiveLocalDb() === db &&
          getActiveOfflineUserId() === uid &&
          getRuntimeAuthEpoch() === epoch
        ) {
          await saveSnapshot(db, PROFILE_SNAPSHOT_KEY, filtersOnly(profile), uid, epoch).catch(() => {});
        }
        return;
      } catch (err) {
        if (unmounted || isSessionStaleError(err) || getAuthSessionGen() !== gen) return;
        if (!isNetworkError(err)) {
          ElMessage.error(err instanceof Error ? err.message : "加载适用条件失败");
          return;
        }
      }
    }

    // Offline fallback: read cached snapshot read-only
    offlineReadOnly.value = true;
    if (db && getActiveOfflineUserId() === uid) {
      const snap = await getSnapshot<Filters>(db, PROFILE_SNAPSHOT_KEY).catch(() => null);
      if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) return;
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
  if (saving.value || loading.value) return;
  if (!online.value || offlineReadOnly.value) {
    ElMessage.warning("离线模式下无法修改适用条件，请联网后重试");
    return;
  }
  const patch: SettingsProfilePatch = {
    department: department.value.trim(),
    grade: grade.value.trim(),
  };

  const gen = getAuthSessionGen();
  const uid = auth.user?.id ?? null;
  const db = getActiveLocalDb();
  const epoch = getRuntimeAuthEpoch();

  saving.value = true;
  try {
    const updated = await patchProfile(patch);
    if (unmounted || getAuthSessionGen() !== gen || auth.user?.id !== uid) return;
    applyProfile(updated);
    auth.applyProfileUpdate(updated);
    if (
      uid != null &&
      db &&
      getActiveLocalDb() === db &&
      getActiveOfflineUserId() === uid &&
      getRuntimeAuthEpoch() === epoch
    ) {
      await saveSnapshot(db, PROFILE_SNAPSHOT_KEY, filtersOnly(updated), uid, epoch).catch(() => {});
    }
    ElMessage.success("适用条件已更新");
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
    <h2 class="tagline">校规适用条件</h2>
    <p class="caption">
      仅在需要筛选校规版本或核对毕业要求时填写。留空不会推断你的年级。更改条件后会重新匹配可用资料。
    </p>
    <p v-if="offlineReadOnly || !online" class="notif-banner" role="status">
      离线模式下只能查看已缓存的条件。重新连接工作区后可编辑。
    </p>
    <p v-if="loading" class="caption">正在加载适用条件…</p>
    <form v-else class="form-grid" @submit.prevent="save">
      <div class="settings-grid-2">
        <label class="field">
          <span>院系（选填）</span>
          <input v-model="department" class="input" maxlength="64" :disabled="saving || !online || offlineReadOnly" />
        </label>
        <label class="field">
          <span>入学年级（选填）</span>
          <input v-model="grade" class="input" maxlength="16" placeholder="例如 2024级" :disabled="saving || !online || offlineReadOnly" />
        </label>
      </div>
      <div class="row">
        <button class="btn btn-primary" type="submit" :disabled="saving || !online || offlineReadOnly">
          {{ saving ? "保存中…" : "保存适用条件" }}
        </button>
        <RouterLink class="btn btn-secondary" to="/graduation">打开毕业自查</RouterLink>
      </div>
    </form>
  </section>
</template>
