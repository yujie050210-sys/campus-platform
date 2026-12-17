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
  border-radius: var(--r-md);
  padding: 24px 20px;
  text-align: center;
  background: var(--card);
  display: flex;
  flex-direction: column;
  align-items: center;
}

.empty.compact {
  padding: 16px 14px;
  border-radius: var(--r-md);
}

.empty__badge {
  width: 34px;
  height: 34px;
  border-radius: 8px;
  background: var(--active);
  border: 1px solid var(--line);
  color: var(--ink-2);
  display: grid;
  place-items: center;
  margin-bottom: 10px;
}

.empty.compact .empty__badge {
  width: 28px;
  height: 28px;
  border-radius: 7px;
  margin-bottom: 6px;
}

.empty__title {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}

.empty__desc {
  margin-top: 4px;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--ink-3);
  max-width: 38em;
}

.empty__action {
  margin-top: 12px;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}
</style>
