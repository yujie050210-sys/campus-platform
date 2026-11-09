<script setup lang="ts">
defineProps<{
  title: string;
  description?: string;
  compact?: boolean;
}>();
</script>

<template>
  <div class="empty" :class="{ compact }">
    <p class="empty__title">{{ title }}</p>
    <p v-if="description" class="empty__desc">{{ description }}</p>
    <div v-if="$slots.default" class="empty__action"><slot /></div>
  </div>
</template>

<style scoped>
.empty {
  border: 1px dashed var(--color-hairline);
  border-radius: var(--radius-lg);
  padding: 44px 24px;
  text-align: center;
  background: var(--color-pearl);
}

.empty.compact {
  padding: 24px;
}

.empty__title {
  font-size: 15px;
  font-weight: 600;
}

.empty__desc {
  margin-top: 6px;
  font-size: 13px;
  color: var(--color-muted);
  max-width: 460px;
  margin-left: auto;
  margin-right: auto;
}

.empty__action {
  margin-top: 16px;
  display: flex;
  justify-content: center;
  gap: 8px;
}
</style>
