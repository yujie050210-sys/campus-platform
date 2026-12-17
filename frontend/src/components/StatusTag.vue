<script setup lang="ts">
import { computed } from "vue";

const props = defineProps<{ status: string; label?: string }>();

const MAP: Record<string, { text: string; tone: string }> = {
  todo: { text: "待完成", tone: "" },
  done: { text: "已完成", tone: "tag-success" },
  archived: { text: "已归档", tone: "" },
  active: { text: "进行中", tone: "tag-blue" },
  running: { text: "专注中", tone: "tag-blue" },
  paused: { text: "已暂停", tone: "tag-warning" },
  completed: { text: "已完成", tone: "tag-success" },
  cancelled: { text: "提前结束", tone: "" },
  draft: { text: "草稿", tone: "" },
  processing: { text: "处理中", tone: "tag-info" },
  ready: { text: "待审核", tone: "tag-warning" },
  published: { text: "已发布", tone: "tag-success" },
  failed: { text: "处理失败", tone: "tag-danger" },
  dead_letter: { text: "死信", tone: "tag-danger" },
  canceled: { text: "已取消", tone: "" },
  withdrawn: { text: "已下架", tone: "" },
  deleted: { text: "已删除", tone: "tag-danger" },
  pending: { text: "待处理", tone: "tag-warning" },
  executing: { text: "执行中", tone: "tag-info" },
  succeeded: { text: "已完成", tone: "tag-success" },
  expired: { text: "已过期", tone: "" },
  resolved: { text: "已解决", tone: "tag-success" },
  queued: { text: "排队中", tone: "" },
  answered: { text: "已回答", tone: "tag-success" },
  clarify: { text: "需要补充", tone: "tag-warning" },
  refused: { text: "未找到依据", tone: "" },
  error: { text: "回答未完成", tone: "tag-danger" },
};

const meta = computed(() => MAP[props.status] || { text: props.status, tone: "" });
</script>

<template>
  <span class="tag" :class="meta.tone">{{ label || meta.text }}</span>
</template>
