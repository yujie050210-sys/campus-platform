<script setup lang="ts">
import { Inbox } from "lucide-vue-next";

defineProps<{
  title: string;
  description?: string;
  compact?: boolean;
}>();
</script>

<template>
  <div class="empty" :class="{ compact }" data-testid="empty-state">
    <div class="empty__badge" aria-hidden="true">
      <Inbox :size="compact ? 18 : 22" />
    </div>
    <p class="empty__title">{{ title }}</p>
    <p v-if="description" class="empty__desc">{{ description }}</p>
    <div v-if="$slots.default" class="empty__action"><slot /></div>
  </div>
</template>

<style scoped>
.empty {
  border: 1px solid var(--line);
  border-radius: 16px;
  padding: 36px 24px;
  text-align: center;
  background: var(--card);
  display: flex;
  flex-direction: column;
  align-items: center;
}

.empty.compact {
  padding: 22px 18px;
  border-radius: 14px;
}

.empty__badge {
  width: 40px;
  height: 40px;
  border-radius: 10px;
  background: var(--bg2);
  border: 1px solid var(--line);
  color: var(--ink-2);
  display: grid;
  place-items: center;
  margin-bottom: 12px;
}

.empty.compact .empty__badge {
  width: 34px;
  height: 34px;
  border-radius: 8px;
  margin-bottom: 8px;
}

.empty__title {
  font-size: 16px;
  font-weight: 640;
  color: var(--ink);
}

.empty__desc {
  margin-top: 6px;
  font-size: 14.5px;
  line-height: 1.6;
  color: var(--ink-2);
  max-width: 36em;
}

.empty__action {
  margin-top: 16px;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
}
</style>
