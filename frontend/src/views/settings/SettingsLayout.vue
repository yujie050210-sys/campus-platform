<script setup lang="ts">
import { computed, nextTick, provide, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  Bot, CalendarDays, ChevronLeft, ChevronRight, CloudCog, Info, Library, Map,
  Monitor, Search, ShieldCheck, SlidersHorizontal, Timer, ListFilter,
} from "lucide-vue-next";
import { PAGE_HEADER_EMBEDDED } from "../../components/PageHeader.vue";
import SettingsGeneralTab from "./SettingsGeneralTab.vue";
import SettingsAcademicTab from "./SettingsAcademicTab.vue";
import SettingsTermTab from "./SettingsTermTab.vue";
import SettingsStudyTab from "./SettingsStudyTab.vue";
import SettingsAiTab from "./SettingsAiTab.vue";
import SettingsMapTab from "./SettingsMapTab.vue";
import SettingsLibraryTab from "./SettingsLibraryTab.vue";
import SettingsAppearanceTab from "./SettingsAppearanceTab.vue";
import SettingsSyncTab from "./SettingsSyncTab.vue";
import SettingsAboutTab from "./SettingsAboutTab.vue";
import PrivacyPage from "../PrivacyPage.vue";
import "./settings.css";

const tabs = [
  { id: "general", label: "通用", icon: SlidersHorizontal, component: SettingsGeneralTab, keywords: "启动 首页 今日 模块 默认 重置" },
  { id: "term", label: "学期与课表", icon: CalendarDays, component: SettingsTermTab, keywords: "周次 作息 节次 开学 导入 成绩 绩点" },
  { id: "academic", label: "适用条件", icon: ListFilter, component: SettingsAcademicTab, keywords: "校规 院系 年级 毕业 自查" },
  { id: "map", label: "校园地图", icon: Map, component: SettingsMapTab, keywords: "画质 标注 校区 楼名 最近浏览 阴影 俯视 图层" },
  { id: "appearance", label: "外观与交互", icon: Monitor, component: SettingsAppearanceTab, keywords: "主题 浅色 深色 系统 玻璃 透明度 密度 对比度 动效" },
  { id: "study", label: "学习与专注", icon: Timer, component: SettingsStudyTab, keywords: "提醒 通知 任务 休息 目标 番茄钟 提示音" },
  { id: "library", label: "知识库", icon: Library, component: SettingsLibraryTab, keywords: "导入 资料 上传 笔记 教材 知识包 Wiki" },
  { id: "ai", label: "AI 模型", icon: Bot, component: SettingsAiTab, keywords: "助手 问答 网关 密钥 API BYOK 检索" },
  { id: "privacy", label: "数据与隐私", icon: ShieldCheck, component: PrivacyPage, keywords: "本地 导出 备份 恢复 删除 清理" },
  { id: "sync", label: "离线与同步", icon: CloudCog, component: SettingsSyncTab, keywords: "缓存 冲突 清理" },
  { id: "about", label: "关于", icon: Info, component: SettingsAboutTab, keywords: "版本 许可 帮助 示例 快捷键" },
] as const;

export type SettingsTabId = typeof tabs[number]["id"];
const route = useRoute();
const router = useRouter();
provide(PAGE_HEADER_EMBEDDED, true);
const search = ref("");
const browsing = ref(false);
const heading = ref<HTMLElement>();
const searchBox = ref<HTMLInputElement>();
const active = computed(() => tabs.find(tab => tab.id === route.params.tab) || tabs[0]);
const results = computed(() => tabs.filter(tab =>
  (tab.label + " " + tab.keywords).toLowerCase().includes(search.value.trim().toLowerCase()),
));

function openGroup() {
  browsing.value = false;
  search.value = "";
  nextTick(() => heading.value?.focus({ preventScroll: true }));
}
function showGroups() {
  browsing.value = true;
  nextTick(() => searchBox.value?.focus());
}
watch(() => route.params.tab, tab => {
  if (route.name !== "settings") return;
  if (tab !== active.value.id) {
    void router.replace({ path: tab === "profile" ? "/settings/academic" : "/settings/general", query: route.query, hash: route.hash });
  }
  if (browsing.value) openGroup();
}, { immediate: true });
</script>

<template>
  <div class="page unified-settings">
    <div class="settings-frame" :class="{ 'show-groups': browsing }">
      <nav class="settings-index" aria-label="设置分组">
        <div class="settings-index-title">设置</div>
        <label class="settings-search">
          <Search :size="16" aria-hidden="true" />
          <input ref="searchBox" v-model="search" type="search" placeholder="搜索设置" aria-label="搜索设置" @keydown.esc="search = ''" />
        </label>
        <RouterLink v-for="tab in results" :key="tab.id" :to="'/settings/' + tab.id" class="settings-nav__item"
          :class="{ 'is-active': active.id === tab.id }" @click="openGroup">
          <span class="settings-icon"><component :is="tab.icon" :size="16" aria-hidden="true" /></span>
          <span>{{ tab.label }}</span>
          <ChevronRight class="settings-mobile" :size="16" aria-hidden="true" />
        </RouterLink>
        <p v-if="!results.length" role="status" class="caption">未找到相关设置</p>
      </nav>
      <div class="settings-detail">
        <div class="settings-heading">
          <button type="button" class="settings-mobile btn btn-quiet" @click="showGroups">
            <ChevronLeft :size="17" aria-hidden="true" />设置
          </button>
          <h1 ref="heading" tabindex="-1" data-page-title>{{ active.label }}</h1>
        </div>
        <component :is="active.component" v-bind="active.id === 'privacy' ? { embedded: true } : {}" />
      </div>
    </div>
  </div>
</template>
