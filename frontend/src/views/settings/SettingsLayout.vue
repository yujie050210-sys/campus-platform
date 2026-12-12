<script setup lang="ts">
import { computed, watch } from "vue";
import type { Component } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  Bot,
  CalendarClock,
  CloudCog,
  Info,
  Palette,
  Shield,
  Target,
  UserCircle2,
} from "lucide-vue-next";
import PageHeader from "../../components/PageHeader.vue";
import { useAuth } from "../../stores/auth";
import SettingsProfileTab from "./SettingsProfileTab.vue";
import SettingsTermTab from "./SettingsTermTab.vue";
import SettingsStudyTab from "./SettingsStudyTab.vue";
import SettingsAiTab from "./SettingsAiTab.vue";
import SettingsAppearanceTab from "./SettingsAppearanceTab.vue";
import SettingsSyncTab from "./SettingsSyncTab.vue";
import SettingsSecurityTab from "./SettingsSecurityTab.vue";
import SettingsAboutTab from "./SettingsAboutTab.vue";

export type SettingsTabId =
  | "profile"
  | "term"
  | "study"
  | "ai"
  | "appearance"
  | "sync"
  | "security"
  | "about";

interface SettingsTabDef {
  id: SettingsTabId;
  label: string;
  studentOnly: boolean;
  icon: Component;
  component: Component;
}

const ALL_TABS: SettingsTabDef[] = [
  { id: "profile", label: "个人与学籍档案", studentOnly: false, icon: UserCircle2, component: SettingsProfileTab },
  { id: "term", label: "学期与课表设置", studentOnly: true, icon: CalendarClock, component: SettingsTermTab },
  { id: "study", label: "学习与专注偏好", studentOnly: true, icon: Target, component: SettingsStudyTab },
  { id: "ai", label: "AI 模型与知识库", studentOnly: false, icon: Bot, component: SettingsAiTab },
  { id: "appearance", label: "外观与提醒", studentOnly: false, icon: Palette, component: SettingsAppearanceTab },
  { id: "sync", label: "离线存储与同步", studentOnly: true, icon: CloudCog, component: SettingsSyncTab },
  { id: "security", label: "账号安全与隐私", studentOnly: false, icon: Shield, component: SettingsSecurityTab },
  { id: "about", label: "帮助与关于", studentOnly: false, icon: Info, component: SettingsAboutTab },
];

const route = useRoute();
const router = useRouter();
const auth = useAuth();

const visibleTabs = computed(() =>
  auth.isAdmin ? ALL_TABS.filter((t) => !t.studentOnly) : ALL_TABS,
);

const rawTab = computed(() => {
  const param = route.params.tab;
  return typeof param === "string" ? param : "";
});

const activeTabDef = computed<SettingsTabDef>(() => {
  const found = visibleTabs.value.find((t) => t.id === rawTab.value);
  return found ?? visibleTabs.value[0];
});

watch(
  [rawTab, () => auth.user?.role],
  ([tab]) => {
    const allowed = Boolean(tab) && visibleTabs.value.some((t) => t.id === tab);
    if (!allowed) {
      void router.replace("/settings/profile");
    }
  },
  { immediate: true },
);
</script>

<template>
  <div class="page">
    <div class="container">
      <PageHeader
        title="设置"
        subtitle="管理个人资料、学期与学习偏好、模型接入、同步缓存及账号安全。"
      />

      <div class="settings-shell">
        <nav class="settings-nav" aria-label="设置分组">
          <RouterLink
            v-for="tab in visibleTabs"
            :key="tab.id"
            :to="`/settings/${tab.id}`"
            class="settings-nav__item"
            :class="{ 'is-active': activeTabDef.id === tab.id }"
          >
            <component :is="tab.icon" :size="15" />
            <span>{{ tab.label }}</span>
          </RouterLink>
        </nav>

        <div class="settings-content">
          <component :is="activeTabDef.component" />
        </div>
      </div>
    </div>
  </div>
</template>
