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
  border: 1.5px dashed var(--line-2);
  border-radius: var(--r-lg);
  padding: 40px 24px;
  text-align: center;
  background-color: var(--card-solid);
  background-image: repeating-linear-gradient(
    120deg,
    var(--well) 0px,
    var(--well) 1px,
    transparent 1px,
    transparent 9px
  );
  display: flex;
  flex-direction: column;
  align-items: center;
}

.empty.compact {
  padding: 22px 18px;
  border-radius: var(--r-md);
}

.empty__badge {
  width: 44px;
  height: 44px;
  border-radius: 16px;
  background: var(--accent-soft);
  color: var(--accent-deep);
  display: grid;
  place-items: center;
  margin-bottom: 12px;
}

.empty.compact .empty__badge {
  width: 34px;
  height: 34px;
  border-radius: 12px;
  margin-bottom: 8px;
}

.empty__title {
  font-size: 15px;
  font-weight: 650;
  color: var(--ink);
}

.empty__desc {
  margin-top: 6px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink-3);
  max-width: 460px;
}

.empty__action {
  margin-top: 16px;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}
</style>
