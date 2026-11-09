<script setup lang="ts">
import { onMounted, ref, type Component } from "vue";
import { useRouter } from "vue-router";
import { Award, Calendar, CreditCard, FileText, MapPin, Printer, Receipt, Wrench } from "lucide-vue-next";
import { loadServices } from "../mock/features";
import StepList from "../components/v3/StepList.vue";
import CiteChip from "../components/v3/CiteChip.vue";
const router = useRouter();
const d = ref<Awaited<ReturnType<typeof loadServices>> | null>(null);
const q = ref("");
const categoryIcons: Record<string, Component> = { calendar: Calendar, "file-text": FileText, printer: Printer, receipt: Receipt, "credit-card": CreditCard, wrench: Wrench, "map-pin": MapPin, award: Award };
const tryPrompts = ["怎么开在读证明", "请假三天怎么走审批", "宿舍网络报修找谁"];
onMounted(async () => { d.value = await loadServices(); });
function ask() { router.push({ path: "/assistant", query: { q: q.value } }); }
</script>
<template>
  <div v-if="d" style="display:flex;flex-direction:column;gap:18px">
    <div class="v3-card" style="display:flex;flex-direction:column;gap:10px">
      <form style="display:flex;gap:10px;align-items:center" @submit.prevent="ask">
        <input v-model="q" placeholder="描述你要办的事，例如「怎么开在读证明」" style="flex:1;height:42px;border:0;border-radius:12px;background:var(--v3-input-bg);padding:0 14px;font-size:12px;color:var(--v3-ink)" />
        <button class="v3-btn" type="submit">问 AI</button>
      </form>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <span style="font-size:10px;color:var(--v3-muted)">试试</span>
        <button v-for="s in tryPrompts" :key="s" type="button" class="v3-chip" style="border:0;cursor:pointer;font-family:inherit" @click="q = s">{{ s }}</button>
      </div>
    </div>
    <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:12px">
      <div v-for="c in d.categories" :key="c.name" class="v3-card svc-cat">
        <span style="display:flex;gap:6px;align-items:center;font-size:12px;font-weight:600;color:var(--v3-ink)"><component :is="categoryIcons[c.icon] || FileText" :size="14" style="color:var(--v3-accent);flex:0 0 auto" />{{ c.name }}</span>
        <span style="display:block;font-size:9.5px;color:var(--v3-muted);margin-top:4px">{{ c.det }}</span>
        <span class="v3-chip" style="margin-top:6px;height:20px;font-size:8px">{{ c.tag }}</span>
      </div>
    </div>
    <div class="v3-card">
      <span style="display:flex;gap:8px;align-items:center;margin-bottom:12px"><b style="font-size:13px;color:var(--v3-ink)">{{ d.flow.name }}</b><CiteChip :text="`依据：${d.flow.sourceRef}`" /></span>
      <StepList :steps="d.flow.steps" />
    </div>
  </div>
</template>