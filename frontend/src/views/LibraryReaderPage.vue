<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRoute } from "vue-router";
import { loadReaderDoc, demoVersionChanges } from "../mock/reader";
import type { ReaderDoc, ReaderParagraph } from "../mock/demo";
import CitationPopover from "../components/v3/CitationPopover.vue";
import VersionDiffCard from "../components/v3/VersionDiffCard.vue";
import CiteChip from "../components/v3/CiteChip.vue";
const route = useRoute();
const doc = ref<ReaderDoc | null>(null);
const activeCite = ref<ReaderParagraph | null>(null);
const showDiff = ref(false);
onMounted(async () => { doc.value = await loadReaderDoc(Number(route.params.docId)); });
</script>
<template>
  <div v-if="doc" style="display:flex;flex-wrap:wrap;gap:18px;align-items:flex-start">
    <div style="flex:1 1 420px;min-width:0;display:flex;flex-direction:column;gap:14px">
      <span style="display:flex;gap:8px;align-items:center">
        <b style="font-size:16px;color:var(--v3-ink)">{{ doc.title }}</b>
        <CiteChip :text="`v${doc.versionNo} · ${doc.publisher} · ${doc.effectiveAt} 生效`" />
        <button type="button" style="border:0;background:var(--v3-cite-bg);border-radius:99px;padding:2px 9px;font-size:9.5px;color:var(--v3-accent);cursor:pointer" @click="showDiff = !showDiff">版本差异</button>
      </span>
      <div class="v3-card" style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
        <b style="font-size:12px;color:var(--v3-ink)">目录</b>
        <a v-for="s in doc.sections" :key="s.id" :href="`#${s.id}`" style="font-size:11.5px;color:var(--v3-accent);text-decoration:none">{{ s.heading }}</a>
      </div>
      <VersionDiffCard v-if="showDiff" old-version="v0" :new-version="`v${doc.versionNo}`" :changes="demoVersionChanges" />
      <section v-for="s in doc.sections" :id="s.id" :key="s.id" class="v3-card">
        <b style="font-size:13px;color:var(--v3-ink)">{{ s.heading }}</b>
        <p v-for="p in s.paragraphs" :key="p.id" :data-hit="p.hit ? '' : undefined"
          @click="p.hit ? (activeCite = p) : undefined"
          :style="{ fontSize: '12px', lineHeight: 1.7, marginTop: '8px', cursor: p.hit ? 'pointer' : 'default', color: p.hit ? 'var(--v3-deep)' : 'var(--v3-soft)', background: p.hit ? 'var(--v3-hit-bg)' : 'transparent', borderRadius: '6px', padding: '4px 6px' }">{{ p.text }}</p>
      </section>
    </div>
    <CitationPopover v-if="activeCite" :text="activeCite.text" :source="doc.title" :version="`v${doc.versionNo}`" :effective-at="doc.effectiveAt" @close="activeCite = null" />
  </div>
</template>
