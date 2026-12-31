<script setup lang="ts">
/**
 * F02-02 @ 选择器（本轮最小）：
 * - 读 GET /projects/{p}/context-options（kinds: file / pack / session，支持 q / cursor / limit）
 * - 标签显示 类型 + 归属 + 预览 + 可移除；三态 本轮 / 会话固定 / 项目默认
 * - 「仅用所选资料」开关（按项目 + 会话槽保存）
 * - 始终展示本轮最终清单：开启「仅用所选资料」时，项目默认项须由用户显式加入本轮
 * - 接口失败或离线：降级为可读提示，已选标签仍可查看与移除，不崩
 *
 * 候选加载绑定项目、会话、工作区与代次：任一变化即取消在途请求并丢弃迟到响应。
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { AtSign, Check, FileText, Loader2, MessageSquare, Package, Plus, X } from "lucide-vue-next";
import {
  formatOwnerLabel,
  KIND_LABELS,
  listContextOptions,
  PROJECT_SOURCE_KINDS,
  type ContextOption,
  type ProjectSourceKind,
} from "../api/projects";
import {
  CONTEXT_STATE_LABELS,
  contextKey,
  useProjects,
  type ContextItem,
  type ContextState,
  type VersionConflict,
} from "../stores/projects";

const props = defineProps<{ projectId: number; conversationId: number | null }>();
const emit = defineEmits<{ (e: "pick", option: ContextOption): void }>();

const store = useProjects();
const STATES: ContextState[] = ["turn", "session", "project"];
const KIND_ICONS = { file: FileText, pack: Package, session: MessageSquare } as const;

const open = ref(false);
const query = ref("");
const kindFilter = ref<"all" | ProjectSourceKind>("all");
const targetState = ref<ContextState>("turn");
const options = ref<ContextOption[]>([]);
const nextCursor = ref<string | null>(null);
const loading = ref(false);
const degraded = ref("");
const loaded = ref(false);
const activeIndex = ref(0);
const searchRef = ref<HTMLInputElement | null>(null);
const triggerRef = ref<HTMLButtonElement | null>(null);
let seq = 0;
let timer: ReturnType<typeof setTimeout> | null = null;
let controller: AbortController | null = null;

const items = computed<ContextItem[]>(() => store.itemsFor(props.projectId, props.conversationId));
const onlySelected = computed(() => store.onlySelected(props.projectId, props.conversationId));
const selectedKeys = computed(() => new Set(items.value.map(contextKey)));
const stateOf = (key: string): ContextState | null => store.stateOf(props.projectId, props.conversationId, key);
/** 本轮最终清单：提交给 /turns 的就是这些。 */
const finalItems = computed(() => store.finalItems(props.projectId, props.conversationId));
const finalKeys = computed(() => new Set(finalItems.value.map(contextKey)));
const isDefaultIncluded = (key: string): boolean =>
  store.isDefaultIncluded(props.projectId, props.conversationId, key);
/** 同一来源多个版本并存、尚未明确选择：必须由用户选定后才能发送（§3.1）。 */
const conflicts = computed<VersionConflict[]>(() =>
  store.versionConflicts(props.projectId, props.conversationId),
);
function pickVersion(conflict: VersionConflict, version: string) {
  store.setVersionPick(props.projectId, props.conversationId, conflict.key, version);
}

function kindLabel(kind: ProjectSourceKind): string {
  return KIND_LABELS[kind];
}

/** 归属：空值回退「当前项目」，英文 scope 键翻译成中文（旧的本地缓存值也走这里）。 */
function ownerLabel(owner: string): string {
  return formatOwnerLabel(owner) || "当前项目";
}

function nextState(state: ContextState): ContextState {
  return STATES[(STATES.indexOf(state) + 1) % STATES.length];
}

async function load(append = false) {
  const mySeq = ++seq;
  const projectId = props.projectId;
  const stamp = store.workspaceStamp();
  controller?.abort();
  controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  loading.value = true;
  if (!append) degraded.value = "";
  const res = await listContextOptions(projectId, {
    q: query.value,
    kinds: kindFilter.value === "all" ? PROJECT_SOURCE_KINDS : [kindFilter.value],
    cursor: append ? nextCursor.value : null,
    limit: 20,
    signal: controller?.signal,
  });
  // 迟到响应：项目或工作区代次已变，丢弃，不回填当前列表
  if (mySeq !== seq || projectId !== props.projectId || stamp !== store.workspaceStamp()) return;
  loading.value = false;
  loaded.value = true;
  options.value = append ? [...options.value, ...res.items] : res.items;
  nextCursor.value = res.nextCursor;
  degraded.value = res.degraded ? res.message || "资料候选暂不可用" : "";
  activeIndex.value = 0;
}

/** 项目、会话、工作区或代次变化：作废在途候选加载并清空旧列表。 */
function invalidate() {
  seq += 1;
  controller?.abort();
  controller = null;
  if (timer) {
    clearTimeout(timer);
    timer = null;
  }
  loading.value = false;
  options.value = [];
  nextCursor.value = null;
  loaded.value = false;
  degraded.value = "";
  activeIndex.value = 0;
  if (open.value) void load(false);
}

function scheduleLoad() {
  if (timer) clearTimeout(timer);
  timer = setTimeout(() => void load(false), 180);
}

function openPicker() {
  open.value = true;
  if (!loaded.value) void load(false);
  void nextTick(() => searchRef.value?.focus({ preventScroll: true }));
}

function closePicker(restoreFocus = true) {
  if (!open.value) return;
  open.value = false;
  if (timer) clearTimeout(timer);
  controller?.abort();
  if (restoreFocus) void nextTick(() => triggerRef.value?.focus({ preventScroll: true }));
}

async function toggle(option: ContextOption) {
  const wasSelected = selectedKeys.value.has(contextKey(option));
  await store.toggleOption(props.projectId, props.conversationId, option, targetState.value);
  if (!wasSelected) emit("pick", option);
}

async function cycle(item: ContextItem) {
  await store.setItemState(props.projectId, props.conversationId, item, nextState(item.state));
}

async function remove(item: ContextItem) {
  await store.removeItem(props.projectId, props.conversationId, contextKey(item));
}

function setOnlySelected(value: boolean) {
  store.setOnlySelected(props.projectId, value, props.conversationId);
}

/** 开启「仅用所选资料」时，把项目默认项显式加入或移出本轮。 */
function toggleDefaultIncluded(item: ContextItem) {
  store.setDefaultIncluded(props.projectId, props.conversationId, contextKey(item), !isDefaultIncluded(contextKey(item)));
}

function move(step: number) {
  if (!options.value.length) return;
  activeIndex.value = (activeIndex.value + step + options.value.length) % options.value.length;
}

function onPopoverKeydown(event: KeyboardEvent) {
  if (event.key === "Escape") {
    event.preventDefault();
    closePicker();
  } else if (event.key === "ArrowDown") {
    event.preventDefault();
    move(1);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    move(-1);
  } else if (event.key === "Enter" && (event.target as HTMLElement)?.tagName === "INPUT") {
    event.preventDefault();
    const option = options.value[activeIndex.value];
    if (option) void toggle(option);
  }
}

watch(query, scheduleLoad);
watch(kindFilter, () => void load(false));
watch(
  () => [props.projectId, props.conversationId, store.workspaceStamp()] as const,
  invalidate,
);

onBeforeUnmount(() => {
  if (timer) clearTimeout(timer);
  controller?.abort();
});

defineExpose({ openPicker, closePicker });
</script>

<template>
  <div class="fo-ctx">
    <div v-if="items.length || open" class="fo-ctx__chips" data-testid="context-chips">
      <span
        v-for="item in items"
        :key="contextKey(item)"
        class="fo-ctx__chip"
        :class="{ 'is-not-final': !finalKeys.has(contextKey(item)) }"
        :data-kind="item.kind"
      >
        <component :is="KIND_ICONS[item.kind]" :size="13" aria-hidden="true" />
        <span class="fo-ctx__chip-text">
          <b>{{ item.title }}</b>
          <small>
            {{ kindLabel(item.kind) }} · {{ ownerLabel(item.owner) }}<template v-if="item.preview"> · {{ item.preview }}</template>
          </small>
        </span>
        <button
          type="button"
          class="fo-ctx__state"
          :data-state="item.state"
          :aria-label="`${item.title}：${CONTEXT_STATE_LABELS[item.state]}，点击切换为${CONTEXT_STATE_LABELS[nextState(item.state)]}`"
          @click="cycle(item)"
        >
          {{ CONTEXT_STATE_LABELS[item.state] }}
        </button>
        <button
          v-if="onlySelected && item.state === 'project'"
          type="button"
          class="fo-ctx__include"
          :aria-pressed="isDefaultIncluded(contextKey(item))"
          :aria-label="`${item.title}：${isDefaultIncluded(contextKey(item)) ? '已加入本轮，点击移出' : '未加入本轮，点击加入'}`"
          :data-testid="`context-include-${contextKey(item)}`"
          @click="toggleDefaultIncluded(item)"
        >
          {{ isDefaultIncluded(contextKey(item)) ? "已加入本轮" : "加入本轮" }}
        </button>
        <button type="button" class="fo-ctx__remove" :aria-label="`移除 ${item.title}`" @click="remove(item)">
          <X :size="12" />
        </button>
      </span>
    </div>

    <div v-if="conflicts.length" class="fo-ctx__conflicts" role="alert" data-testid="context-version-conflicts">
      <p class="fo-ctx__note">同一资料选中了多个版本，请明确选择本轮要用的版本；未选择前不会发送。</p>
      <div v-for="conflict in conflicts" :key="conflict.key" class="fo-ctx__conflict">
        <b>{{ conflict.title }}</b>
        <button
          v-for="candidate in conflict.candidates"
          :key="candidate.version"
          type="button"
          class="fo-ctx__include"
          :data-testid="`context-version-${conflict.key}-${candidate.version}`"
          @click="pickVersion(conflict, candidate.version)"
        >
          v{{ candidate.version }} · {{ CONTEXT_STATE_LABELS[candidate.state] }}
        </button>
      </div>
    </div>

    <div class="fo-ctx__bar">
      <button
        ref="triggerRef"
        type="button"
        class="fo-ctx__trigger"
        :aria-expanded="open"
        aria-haspopup="dialog"
        aria-label="添加资料"
        data-testid="context-picker-trigger"
        @click="open ? closePicker() : openPicker()"
      >
        <Plus :size="16" />
      </button>
      <span class="fo-ctx__split" aria-hidden="true" />
      <button
        type="button"
        class="fo-ctx__only"
        role="switch"
        :aria-checked="onlySelected"
        data-testid="context-only-selected"
        @click="setOnlySelected(!onlySelected)"
      >
        <span class="fo-ctx__switch" aria-hidden="true"><i /></span>
        仅用所选资料
      </button>
      <span class="fo-ctx__final" data-testid="context-final-count">本轮将使用 {{ finalItems.length }} 项</span>
      <span v-if="store.sourcesError" class="fo-ctx__warn" role="status">{{ store.sourcesError }}</span>
    </div>

    <div
      v-if="open"
      class="fo-ctx__pop"
      role="dialog"
      aria-label="选择资料"
      data-testid="context-picker"
      @keydown="onPopoverKeydown"
    >
      <div class="fo-ctx__search">
        <AtSign :size="14" aria-hidden="true" />
        <input
          ref="searchRef"
          v-model="query"
          type="text"
          placeholder="搜索文件、知识包或会话"
          aria-label="搜索资料候选"
          autocomplete="off"
        />
        <button type="button" class="fo-ctx__close" aria-label="关闭选择器" @click="closePicker()">
          <X :size="14" />
        </button>
      </div>

      <div class="fo-ctx__row" role="group" aria-label="资料类型">
        <button
          type="button"
          class="fo-ctx__seg"
          :aria-pressed="kindFilter === 'all'"
          @click="kindFilter = 'all'"
        >
          全部
        </button>
        <button
          v-for="kind in PROJECT_SOURCE_KINDS"
          :key="kind"
          type="button"
          class="fo-ctx__seg"
          :aria-pressed="kindFilter === kind"
          @click="kindFilter = kind"
        >
          {{ kindLabel(kind) }}
        </button>
      </div>

      <div class="fo-ctx__row" role="radiogroup" aria-label="添加到">
        <button
          v-for="state in STATES"
          :key="state"
          type="button"
          role="radio"
          class="fo-ctx__seg"
          :aria-checked="targetState === state"
          @click="targetState = state"
        >
          {{ CONTEXT_STATE_LABELS[state] }}
        </button>
      </div>

      <ul class="fo-ctx__list" role="listbox" aria-label="资料候选">
        <li v-if="degraded" class="fo-ctx__note" role="status" data-testid="context-degraded">
          资料候选暂不可用（{{ degraded }}）。已选资料仍可查看与移除。
        </li>
        <li v-else-if="!loading && !options.length" class="fo-ctx__note">没有匹配的已授权资料。</li>
        <li
          v-for="(option, index) in options"
          :key="contextKey(option)"
          role="option"
          :aria-selected="selectedKeys.has(contextKey(option))"
          class="fo-ctx__opt"
          :class="{ 'is-active': index === activeIndex }"
          @mouseenter="activeIndex = index"
        >
          <button type="button" class="fo-ctx__opt-btn" @click="toggle(option)">
            <component :is="KIND_ICONS[option.kind]" :size="15" aria-hidden="true" />
            <span class="fo-ctx__opt-text">
              <b>{{ option.title }}</b>
              <small>{{ kindLabel(option.kind) }} · {{ ownerLabel(option.owner) }}</small>
              <small v-if="option.preview" class="fo-ctx__preview">{{ option.preview }}</small>
            </span>
            <span v-if="stateOf(contextKey(option))" class="fo-ctx__picked">
              <Check :size="13" /> {{ CONTEXT_STATE_LABELS[stateOf(contextKey(option))!] }}
            </span>
          </button>
        </li>
      </ul>

      <div class="fo-ctx__foot">
        <span v-if="loading" class="fo-ctx__note"><Loader2 :size="13" class="fo-ctx__spin" /> 加载中…</span>
        <button v-else-if="nextCursor" type="button" class="fo-ctx__more" @click="load(true)">加载更多</button>
        <span class="fo-ctx__grow" />
        <span class="fo-ctx__hint">↑↓ 选择 · Enter 选中 · Esc 关闭</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.fo-ctx {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.fo-ctx__chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.fo-ctx__chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  min-width: 0;
  padding: 4px 4px 4px 9px;
  border: 1px solid var(--fo-line, #e6e8ec);
  border-radius: 11px;
  background: var(--fo-soft, #f5f6f8);
  color: var(--fo-txt, #363940);
  font-size: 12.5px;
}

/* 已选但不在本轮最终清单里（仅用所选开启时的项目默认项）：弱化显示，不静默提交 */
.fo-ctx__chip.is-not-final {
  opacity: 0.62;
}

.fo-ctx__chip-text {
  min-width: 0;
  display: flex;
  flex-direction: column;
  line-height: 1.35;
}

.fo-ctx__chip-text b {
  font-weight: 500;
  color: var(--fo-ink, #1d2024);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fo-ctx__chip-text small {
  font-size: 11.5px;
  color: var(--fo-muted, #696e76);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fo-ctx__state,
.fo-ctx__remove,
.fo-ctx__close {
  flex: 0 0 auto;
  display: inline-grid;
  place-items: center;
  border: 0;
  background: none;
  color: var(--fo-muted, #696e76);
  font: inherit;
  cursor: pointer;
}

.fo-ctx__state {
  height: 22px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid var(--fo-line, #e6e8ec);
  background: var(--fo-base, #fff);
  font-size: 11.5px;
  white-space: nowrap;
}

.fo-ctx__state[data-state="session"] {
  color: var(--fo-ink, #1d2024);
  font-weight: 600;
}

.fo-ctx__state[data-state="project"] {
  border-style: dashed;
  color: var(--fo-ink, #1d2024);
}

.fo-ctx__remove {
  width: 22px;
  height: 22px;
  border-radius: 8px;
}

.fo-ctx__bar {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
  color: var(--fo-muted, #696e76);
  font-size: 12.5px;
}

.fo-ctx__trigger {
  display: inline-grid;
  place-items: center;
  width: 31px;
  height: 31px;
  padding: 0;
  border: 0;
  border-radius: 9px;
  background: none;
  color: inherit;
  cursor: pointer;
}

.fo-ctx__trigger:hover,
.fo-ctx__only:hover,
.fo-ctx__remove:hover,
.fo-ctx__close:hover {
  background: var(--fo-hover, rgba(34, 43, 56, 0.043));
  color: var(--fo-ink, #1d2024);
}

.fo-ctx__split {
  height: 14px;
  border-left: 1px solid var(--fo-line, #e6e8ec);
}

.fo-ctx__only {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 31px;
  padding: 0 6px;
  border: 0;
  border-radius: 9px;
  background: none;
  color: inherit;
  font: inherit;
  cursor: pointer;
}

.fo-ctx__switch {
  position: relative;
  width: 26px;
  height: 16px;
  border-radius: 999px;
  background: var(--fo-line, #e6e8ec);
  transition: background-color 0.15s ease;
}

.fo-ctx__switch i {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--fo-base, #fff);
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.2);
  transition: transform 0.15s ease;
}

.fo-ctx__only[aria-checked="true"] .fo-ctx__switch {
  background: var(--fo-ink, #1d2024);
}

.fo-ctx__only[aria-checked="true"] .fo-ctx__switch i {
  transform: translateX(10px);
}

.fo-ctx__final {
  flex: 0 0 auto;
  font-size: 12px;
  color: var(--fo-muted, #696e76);
  white-space: nowrap;
}

.fo-ctx__include {
  flex: 0 0 auto;
  height: 22px;
  padding: 0 8px;
  border: 1px dashed var(--fo-border-focus, #afb7c4);
  border-radius: 999px;
  background: var(--fo-base, #fff);
  color: var(--fo-txt, #363940);
  font: inherit;
  font-size: 11.5px;
  white-space: nowrap;
  cursor: pointer;
}

.fo-ctx__include[aria-pressed="true"] {
  border-style: solid;
  background: var(--fo-soft, #f5f6f8);
  color: var(--fo-ink, #1d2024);
  font-weight: 600;
}

.fo-ctx__conflicts {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border: 1px solid var(--fo-border-focus, #afb7c4);
  border-radius: 11px;
  background: var(--fo-soft, #f5f6f8);
}

.fo-ctx__conflicts .fo-ctx__note {
  padding: 0;
}

.fo-ctx__conflict {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
}

.fo-ctx__conflict b {
  font-weight: 500;
}

.fo-ctx__warn {
  min-width: 0;
  font-size: 12px;
  color: var(--warn, #a64b08);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fo-ctx__pop {
  position: absolute;
  left: 0;
  bottom: calc(100% + 8px);
  z-index: 30;
  width: min(420px, 100%);
  max-height: min(60vh, 460px);
  display: flex;
  flex-direction: column;
  padding: 8px;
  border: 1px solid var(--fo-border, #d9dce0);
  border-radius: 17px;
  background: var(--fo-base, #fff);
  box-shadow: 0 4px 15px -5px rgba(25, 32, 53, 0.094), 0 1.2px 3px rgba(16, 20, 41, 0.031);
  color: var(--fo-txt, #363940);
  font-size: 13px;
}

.fo-ctx__search {
  display: flex;
  align-items: center;
  gap: 7px;
  height: 32px;
  padding: 0 4px 0 9px;
  border: 1px solid var(--fo-line, #e6e8ec);
  border-radius: 11px;
}

.fo-ctx__search input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  background: none;
  color: var(--fo-ink, #1d2024);
  font: inherit;
}

.fo-ctx__close {
  width: 24px;
  height: 24px;
  border-radius: 8px;
}

.fo-ctx__row {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 7px;
}

.fo-ctx__seg {
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--fo-line, #e6e8ec);
  border-radius: 999px;
  background: none;
  color: var(--fo-muted, #696e76);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.fo-ctx__seg[aria-pressed="true"],
.fo-ctx__seg[aria-checked="true"] {
  background: var(--fo-soft, #f5f6f8);
  border-color: var(--fo-border-focus, #afb7c4);
  color: var(--fo-ink, #1d2024);
  font-weight: 600;
}

.fo-ctx__list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin: 7px 0 0;
  padding: 0;
  list-style: none;
  scrollbar-width: thin;
}

.fo-ctx__opt {
  border-radius: 11px;
}

.fo-ctx__opt.is-active {
  background: var(--fo-hover, rgba(34, 43, 56, 0.043));
}

.fo-ctx__opt-btn {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  width: 100%;
  padding: 8px 9px;
  border: 0;
  border-radius: 11px;
  background: none;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.fo-ctx__opt-btn svg {
  flex: none;
  margin-top: 2px;
}

.fo-ctx__opt-text {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
  line-height: 1.4;
}

.fo-ctx__opt-text b {
  font-weight: 500;
  color: var(--fo-ink, #1d2024);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fo-ctx__opt-text small {
  font-size: 12px;
  color: var(--fo-muted, #696e76);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fo-ctx__preview {
  white-space: normal !important;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.fo-ctx__picked {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 12px;
  color: var(--fo-ink, #1d2024);
  font-weight: 600;
}

.fo-ctx__note {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  padding: 10px 9px;
  font-size: 12.5px;
  color: var(--fo-muted, #696e76);
}

.fo-ctx__foot {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
  padding: 6px 4px 0;
  border-top: 1px solid var(--fo-line, #e6e8ec);
  font-size: 12px;
  color: var(--fo-muted, #696e76);
}

.fo-ctx__foot .fo-ctx__note {
  padding: 0;
}

.fo-ctx__more {
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--fo-line, #e6e8ec);
  border-radius: 9px;
  background: none;
  color: var(--fo-ink, #1d2024);
  font: inherit;
  cursor: pointer;
}

.fo-ctx__grow {
  flex: 1;
}

.fo-ctx__spin {
  animation: fo-ctx-spin 0.9s linear infinite;
}

@keyframes fo-ctx-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .fo-ctx__spin {
    animation: none;
  }

  .fo-ctx__switch,
  .fo-ctx__switch i {
    transition: none;
  }
}
</style>
