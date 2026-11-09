<script setup lang="ts">
import { FileText } from "lucide-vue-next";
defineProps<{ text: string }>();
</script>
<template><span class="v3-cite"><FileText :size="11" />{{ text }}</span></template>