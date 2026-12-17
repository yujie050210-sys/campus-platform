<script setup lang="ts">
import { computed, provide, watch } from "vue";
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
import PageHeader, { PAGE_HEADER_EMBEDDED } from "../../components/PageHeader.vue";
import SettingsProfileTab from "./SettingsProfileTab.vue";
import SettingsTermTab from "./SettingsTermTab.vue";
import SettingsStudyTab from "./SettingsStudyTab.vue";
import SettingsAiTab from "./SettingsAiTab.vue";
import SettingsAppearanceTab from "./SettingsAppearanceTab.vue";
import SettingsSyncTab from "./SettingsSyncTab.vue";
import SettingsAboutTab from "./SettingsAboutTab.vue";
import PrivacyPage from "../PrivacyPage.vue";

export type SettingsTabId =
  | "profile"
  | "term"
  | "study"
  | "ai"
  | "appearance"
  | "sync"
  | "privacy"
  | "about";

interface SettingsTabDef {
  id: SettingsTabId;
  label: string;
  icon: Component;
  component: Component;
  props?: Record<string, unknown>;
}

const ALL_TABS: SettingsTabDef[] = [
  { id: "profile", label: "个人与学籍档案", icon: UserCircle2, component: SettingsProfileTab },
  { id: "term", label: "学期与课表设置", icon: CalendarClock, component: SettingsTermTab },
  { id: "study", label: "学习与专注偏好", icon: Target, component: SettingsStudyTab },
  { id: "ai", label: "AI 模型与知识库", icon: Bot, component: SettingsAiTab },
  { id: "appearance", label: "外观与提醒", icon: Palette, component: SettingsAppearanceTab },
  { id: "sync", label: "离线存储与同步", icon: CloudCog, component: SettingsSyncTab },
  { id: "privacy", label: "隐私与数据", icon: Shield, component: PrivacyPage, props: { embedded: true } },
  { id: "about", label: "帮助与关于", icon: Info, component: SettingsAboutTab },
];

const route = useRoute();
const router = useRouter();
provide(PAGE_HEADER_EMBEDDED, true);

const visibleTabs = computed(() => ALL_TABS);

const rawTab = computed(() => {
  const param = route.params.tab;
  return typeof param === "string" ? param : "";
});

const activeTabDef = computed<SettingsTabDef>(() => {
  const found = visibleTabs.value.find((t) => t.id === rawTab.value);
  return found ?? visibleTabs.value[0];
});

watch(
  rawTab,
  (tab) => {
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
        eyebrow="工作区偏好"
        title="设置"
        subtitle="管理本地画像、学期与学习偏好、模型接入、同步缓存及隐私数据。"
        :embedded="false"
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
          <component :is="activeTabDef.component" v-bind="activeTabDef.props || {}" />
        </div>
      </div>
    </div>
  </div>
</template>
