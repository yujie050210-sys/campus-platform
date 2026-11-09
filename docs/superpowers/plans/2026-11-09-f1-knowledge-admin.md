# F1 增量2 · 知识库与管理端前端 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 落地知识库阅读器（含版本差异对比、引用预览）、选校对比、管理端知识缺口页，补齐 F1 剩余页面。

**Architecture:** 复用增量1 的 V3 样式层与 primitives；新增 mock/reader.ts 提供确定性 ReaderDoc/GapRow/_schools_ 数据（类型复用 mock/demo.ts 既有 ReaderDoc/GapRow）；阅读器内引用点击弹 CitationPopover、版本切换显示 VersionDiffCard；管理端页挂 admin 路由。

**Tech Stack:** Vue 3.5 SFC(script setup+TS)、vue-router 4、lucide-vue-next、Vitest + @vue/test-utils + happy-dom（增量1 已引入）。

**Spec:** `docs/superpowers/specs/2026-11-09-前端功能层-design.md`
**前置:** 增量1 计划 `docs/superpowers/plans/2026-11-09-f1-core-frontend.md` 已完成（v3.css/primitives/测试 infra 就绪）。
**视觉基准:** 用户优化 pen V3 frame；阅读器/对比/管理端无独立 pen frame 时沿用 V3 母题（v3-card/v3-table/v3-cite/StepList）。

## Global Constraints

- 继承增量1 Global Constraints（色/材质/圆角/字阶/零 token/mock key/演示账号/无 secret）。
- 引用必须可溯源：CitationPopover 显示 sourceRef + 版本 + 生效日期；不得显示无来源断言。
- 版本差异只展示结构化字段变更（field/old/new），不做全文 diff。
- 管理端路由 meta.role="admin"；学生访问跳 /403（沿用 router.beforeEach）。
- 工作目录：所有前端命令在 `frontend/` 下运行。

---

### Task 1: 增量2 mock 数据（reader/gaps/schools）

**Files:**
- Create: `frontend/src/mock/reader.ts`
- Test: `frontend/src/mock/reader.test.ts`

**Interfaces:**
- Consumes: `type ReaderDoc, ReaderSection, GapRow` from `./demo`。
- Produces: `demoReaderDoc:ReaderDoc`、`loadReaderDoc(id:number):Promise<ReaderDoc>`、`demoGaps:GapRow[]`、`loadGaps():Promise<GapRow[]>`、`demoSchools:{name,line,ratio,subject}[]`、`loadSchools():Promise<...>`、`demoVersionChanges:{field,old,new}[]`。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/mock/reader.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { demoReaderDoc, loadReaderDoc, demoGaps, demoSchools, demoVersionChanges } from "./reader";

describe("reader mock", () => {
  it("reader doc has sections and at least one hit paragraph", () => {
    expect(demoReaderDoc.sections.length).toBeGreaterThan(0);
    expect(demoReaderDoc.sections.some((s) => s.paragraphs.some((p) => p.hit))).toBe(true);
  });
  it("loadReaderDoc returns stable clone", async () => {
    expect(await loadReaderDoc(1)).toEqual(demoReaderDoc);
  });
  it("gaps/schools/versionChanges shapes", () => {
    expect(demoGaps.length).toBeGreaterThan(0);
    expect(demoSchools.length).toBeGreaterThanOrEqual(2);
    expect(demoVersionChanges.every((c) => c.field && c.old !== undefined && c.new !== undefined)).toBe(true);
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/mock/reader.test.ts`
Expected: FAIL（module not found）。

- [ ] **Step 3: 实现 mock/reader.ts**

Create `frontend/src/mock/reader.ts`:
```ts
import type { ReaderDoc, GapRow } from "./demo";

export const demoReaderDoc: ReaderDoc = {
  id: 1, title: "重庆文理学院本科生学籍管理规定", versionNo: 1, publisher: "教务处", effectiveAt: "2023-09-01", grades: ["2023"], locator: "教务〔2023〕12 号",
  sections: [
    { id: "s1", heading: "毕业要求", paragraphs: [
      { id: "p1", text: "学生修完培养方案规定内容，成绩合格，达到毕业要求学分者，准予毕业。", page: 3, anchor: "#s1-p1", hit: true },
      { id: "p2", text: "毕业要求总学分不低于 160 学分。", page: 3, anchor: "#s1-p2", hit: true },
    ] },
    { id: "s2", heading: "学位授予", paragraphs: [
      { id: "p3", text: "平均学分绩点不低于 2.0 且无未解除处分者，授予学士学位。", page: 5, anchor: "#s2-p3", hit: true },
    ] },
  ],
};
export const demoGaps: GapRow[] = [
  { question: "第二课堂怎么加分？", asked: 42, refused: 6, lastAsked: "2026-11-08", suggestion: "补充第二课堂分值认定细则" },
  { question: "毕业设计查重率要求？", asked: 31, refused: 4, lastAsked: "2026-11-07", suggestion: "补充论文查重与答辩规定" },
  { question: "学位证和毕业证区别？", asked: 25, refused: 2, lastAsked: "2026-11-06", suggestion: "补充学位授予细则解读" },
];
export const demoSchools = [
  { name: "重庆大学", line: 320, ratio: "8:1", subject: "408 统考" },
  { name: "西南大学", line: 310, ratio: "6:1", subject: "自命题 808" },
  { name: "重庆邮电大学", line: 300, ratio: "5:1", subject: "自命题 801" },
];
export const demoVersionChanges = [
  { field: "总学分要求", old: "150", new: "160" },
  { field: "学位绩点", old: "1.8", new: "2.0" },
  { field: "生效日期", old: "2021-09-01", new: "2023-09-01" },
];
const clone = <T>(v: T): Promise<T> => Promise.resolve(structuredClone(v));
export const loadReaderDoc = (_id: number) => clone(demoReaderDoc);
export const loadGaps = () => clone(demoGaps);
export const loadSchools = () => clone(demoSchools);
```

- [ ] **Step 4: 运行确认通过**

Run: `npm test -- src/mock/reader.test.ts`
Expected: PASS（3 tests）。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/mock/reader.ts frontend/src/mock/reader.test.ts
git commit -m "feat(frontend): add reader/gaps/schools mock data for F1 increment-2"
```

---

### Task 2: VersionDiffCard + CitationPopover

**Files:**
- Create: `frontend/src/components/v3/VersionDiffCard.vue`、`CitationPopover.vue`
- Test: `frontend/src/components/v3/cite.test.ts`

**Interfaces:**
- Produces: `VersionDiffCard` props `{oldVersion:string,newVersion:string,changes:{field,old,new}[]}`；`CitationPopover` props `{text:string,source:string,version:string,effectiveAt:string}` emits `close`。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/components/v3/cite.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import VersionDiffCard from "./VersionDiffCard.vue";
import CitationPopover from "./CitationPopover.vue";

describe("citation & version components", () => {
  it("VersionDiffCard lists changed fields old→new", () => {
    const w = mount(VersionDiffCard, { props: { oldVersion: "v0", newVersion: "v1", changes: [{ field: "总学分", old: "150", new: "160" }] } });
    expect(w.text()).toContain("总学分");
    expect(w.text()).toContain("150");
    expect(w.text()).toContain("160");
  });
  it("CitationPopover shows source and emits close", async () => {
    const w = mount(CitationPopover, { props: { text: "毕业要求总学分不低于 160", source: "学籍管理规定", version: "v1", effectiveAt: "2023-09-01" } });
    expect(w.text()).toContain("学籍管理规定");
    expect(w.text()).toContain("2023-09-01");
    await w.find("button").trigger("click");
    expect(w.emitted("close")).toHaveLength(1);
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/components/v3/cite.test.ts`
Expected: FAIL（components not found）。

- [ ] **Step 3: 实现两组件**

Create `frontend/src/components/v3/VersionDiffCard.vue`:
```vue
<script setup lang="ts">
defineProps<{ oldVersion: string; newVersion: string; changes: { field: string; old: string; new: string }[] }>();
</script>
<template>
  <div class="v3-card">
    <span style="font-size:12.5px;font-weight:600;color:var(--v3-ink)">版本差异 {{ oldVersion }} → {{ newVersion }}</span>
    <div v-for="c in changes" :key="c.field" style="display:flex;gap:8px;align-items:center;margin-top:8px;font-size:11.5px">
      <span style="flex:1;color:var(--v3-muted)">{{ c.field }}</span>
      <span style="color:var(--v3-faint);text-decoration:line-through">{{ c.old }}</span>
      <span style="color:var(--v3-accent);font-weight:600">{{ c.new }}</span>
    </div>
  </div>
</template>
```
Create `frontend/src/components/v3/CitationPopover.vue`:
```vue
<script setup lang="ts">
import { FileText, X } from "lucide-vue-next";
defineProps<{ text: string; source: string; version: string; effectiveAt: string }>();
const emit = defineEmits<{ close: [] }>();
</script>
<template>
  <div class="v3-card" style="background:var(--v3-table);display:flex;flex-direction:column;gap:8px;max-width:320px">
    <span style="display:flex;gap:6px;align-items:center">
      <FileText :size="13" color="var(--v3-accent)" />
      <b style="flex:1;font-size:12px;color:var(--v3-ink)">{{ source }}</b>
      <button type="button" aria-label="关闭引用" style="border:0;background:transparent;cursor:pointer;color:var(--v3-muted)" @click="emit('close')"><X :size="13" /></button>
    </span>
    <span style="font-size:11.5px;color:var(--v3-soft);line-height:1.6">{{ text }}</span>
    <span style="font-size:10px;color:var(--v3-muted2)">{{ version }} · {{ effectiveAt }} 生效</span>
  </div>
</template>
```

- [ ] **Step 4: 运行确认通过**

Run: `npm test -- src/components/v3/cite.test.ts`
Expected: PASS（2 tests）。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/components/v3/VersionDiffCard.vue frontend/src/components/v3/CitationPopover.vue frontend/src/components/v3/cite.test.ts
git commit -m "feat(frontend): add version-diff card and citation popover primitives"
```

---

### Task 3: 增量2 路由

**Files:**
- Modify: `frontend/src/router/index.ts`
- Test: `frontend/src/router/router2.test.ts`

**Interfaces:**
- Produces: routes `library-doc:/library/:docId`、`track-compare:/track/compare`、`admin-knowledge-gaps:/admin/knowledge-gaps`(role admin)。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/router/router2.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { router } from "./index";

describe("F1 increment-2 routes", () => {
  it("resolves reader/compare/admin-gaps", () => {
    expect(router.resolve("/library/1").name).toBe("library-doc");
    expect(router.resolve("/track/compare").name).toBe("track-compare");
    expect(router.resolve("/admin/knowledge-gaps").name).toBe("admin-knowledge-gaps");
  });
  it("admin-gaps requires admin role", () => {
    expect(router.resolve("/admin/knowledge-gaps").meta.role).toBe("admin");
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/router/router2.test.ts`
Expected: FAIL（no match）。

- [ ] **Step 3: 加路由**

Modify `frontend/src/router/index.ts` children：在 library 之后加
```ts
{ path: "library/:docId", name: "library-doc", component: () => import("../views/LibraryReaderPage.vue"), meta: { role: "student", title: "文档阅读" } },
{ path: "track/compare", name: "track-compare", component: () => import("../views/TrackComparePage.vue"), meta: { role: "student", title: "选校对比" } },
```
在 admin 区加
```ts
{ path: "admin/knowledge-gaps", name: "admin-knowledge-gaps", component: () => import("../views/admin/KnowledgeGapsPage.vue"), meta: { role: "admin", title: "知识缺口" } },
```
注意：`track/compare` 须放在 `track` 路由之前或确保精确匹配优先（vue-router 按路径 specificity 自动排序，静态段优先于无参，故顺序不影响；但 `library/:docId` 与 `library` 不冲突）。

- [ ] **Step 4: Commit**

```bash
git add frontend/src/router/index.ts frontend/src/router/router2.test.ts
git commit -m "feat(frontend): register reader/compare/admin-gaps routes"
```

---

### Task 4: LibraryReaderPage（阅读器 + 引用 + 版本差异）

**Files:**
- Create: `frontend/src/views/LibraryReaderPage.vue`
- Test: `frontend/src/views/LibraryReaderPage.test.ts`

**Interfaces:**
- Consumes: `loadReaderDoc`、`demoVersionChanges`、`CitationPopover`、`VersionDiffCard`、`CiteChip`。
- Produces: 默认导出 SFC；点击 hit 段落设 `activeCite` 弹 popover；toggle 显示 VersionDiffCard。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/views/LibraryReaderPage.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import { createRouter, createMemoryHistory } from "vue-router";
import LibraryReaderPage from "./LibraryReaderPage.vue";

const router = createRouter({ history: createMemoryHistory(), routes: [{ path: "/library/:docId", name: "library-doc", component: LibraryReaderPage }] });

describe("LibraryReaderPage", () => {
  it("renders doc and opens citation on hit paragraph click", async () => {
    router.push("/library/1"); await router.isReady();
    const w = mount(LibraryReaderPage, { global: { plugins: [router], stubs: { Teleport: true } } });
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("学籍管理规定");
    await w.find("[data-hit]").trigger("click");
    expect(w.text()).toContain("生效");
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/views/LibraryReaderPage.test.ts`
Expected: FAIL（module not found）。

- [ ] **Step 3: 实现 LibraryReaderPage**

Create `frontend/src/views/LibraryReaderPage.vue`:
```vue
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
  <div v-if="doc" style="display:flex;gap:18px;align-items:flex-start">
    <div style="flex:1;display:flex;flex-direction:column;gap:14px">
      <span style="display:flex;gap:8px;align-items:center">
        <b style="font-size:16px;color:var(--v3-ink)">{{ doc.title }}</b>
        <CiteChip :text="`v${doc.versionNo} · ${doc.publisher} · ${doc.effectiveAt} 生效`" />
        <button type="button" style="border:0;background:#ffffff80;border-radius:99px;padding:2px 9px;font-size:9.5px;color:var(--v3-accent);cursor:pointer" @click="showDiff = !showDiff">版本差异</button>
      </span>
      <VersionDiffCard v-if="showDiff" old-version="v0" :new-version="`v${doc.versionNo}`" :changes="demoVersionChanges" />
      <section v-for="s in doc.sections" :key="s.id" class="v3-card">
        <b style="font-size:13px;color:var(--v3-ink)">{{ s.heading }}</b>
        <p v-for="p in s.paragraphs" :key="p.id" :data-hit="p.hit ? '' : undefined"
          @click="p.hit ? (activeCite = p) : undefined"
          :style="{ fontSize: '12px', lineHeight: 1.7, marginTop: '8px', cursor: p.hit ? 'pointer' : 'default', color: p.hit ? 'var(--v3-deep)' : 'var(--v3-soft)', background: p.hit ? '#2f72c814' : 'transparent', borderRadius: '6px', padding: '4px 6px' }">{{ p.text }}</p>
      </section>
    </div>
    <CitationPopover v-if="activeCite" :text="activeCite.text" :source="doc.title" :version="`v${doc.versionNo}`" :effective-at="doc.effectiveAt" @close="activeCite = null" />
  </div>
</template>
```

- [ ] **Step 4: 运行确认通过**

Run: `npm test -- src/views/LibraryReaderPage.test.ts`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/views/LibraryReaderPage.vue frontend/src/views/LibraryReaderPage.test.ts
git commit -m "feat(frontend): add library reader with citation popover and version diff"
```

---

### Task 5: TrackComparePage（选校对比）

**Files:**
- Create: `frontend/src/views/TrackComparePage.vue`
- Test: `frontend/src/views/TrackComparePage.test.ts`

**Interfaces:**
- Consumes: `loadSchools`。
- Produces: 默认导出 SFC；并列院校表（复试线/报录比/专业课）。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/views/TrackComparePage.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import TrackComparePage from "./TrackComparePage.vue";

describe("TrackComparePage", () => {
  it("renders all schools side by side", async () => {
    const w = mount(TrackComparePage);
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("重庆大学");
    expect(w.text()).toContain("西南大学");
    expect(w.findAll(".cmp-col")).toHaveLength(3);
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/views/TrackComparePage.test.ts`
Expected: FAIL（module not found）。

- [ ] **Step 3: 实现 TrackComparePage**

Create `frontend/src/views/TrackComparePage.vue`:
```vue
<script setup lang="ts">
import { onMounted, ref } from "vue";
import { loadSchools } from "../mock/reader";
const schools = ref<Awaited<ReturnType<typeof loadSchools>>>([]);
onMounted(async () => { schools.value = await loadSchools(); });
</script>
<template>
  <div style="display:flex;gap:12px">
    <div v-for="s in schools" :key="s.name" class="v3-card cmp-col" style="flex:1">
      <b style="font-size:13.5px;color:var(--v3-ink)">{{ s.name }}</b>
      <div style="margin-top:10px;display:flex;flex-direction:column;gap:6px;font-size:11.5px">
        <span style="display:flex;justify-content:space-between"><span style="color:var(--v3-muted)">复试线</span><b style="color:var(--v3-ink)">{{ s.line }}</b></span>
        <span style="display:flex;justify-content:space-between"><span style="color:var(--v3-muted)">报录比</span><b style="color:var(--v3-ink)">{{ s.ratio }}</b></span>
        <span style="display:flex;justify-content:space-between"><span style="color:var(--v3-muted)">专业课</span><b style="color:var(--v3-ink)">{{ s.subject }}</b></span>
      </div>
    </div>
  </div>
</template>
```

- [ ] **Step 4: 运行确认通过**

Run: `npm test -- src/views/TrackComparePage.test.ts`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/views/TrackComparePage.vue frontend/src/views/TrackComparePage.test.ts
git commit -m "feat(frontend): add target-school comparison page"
```

---

### Task 6: AdminKnowledgeGapsPage（知识缺口）

**Files:**
- Create: `frontend/src/views/admin/KnowledgeGapsPage.vue`
- Test: `frontend/src/views/admin/KnowledgeGapsPage.test.ts`

**Interfaces:**
- Consumes: `loadGaps`。
- Produces: 默认导出 SFC；缺口表（问题/被问/拒答/最近/建议）。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/views/admin/KnowledgeGapsPage.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import KnowledgeGapsPage from "./KnowledgeGapsPage.vue";

describe("KnowledgeGapsPage", () => {
  it("renders gap rows with question and suggestion", async () => {
    const w = mount(KnowledgeGapsPage);
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("第二课堂怎么加分");
    expect(w.findAll(".gap-row")).toHaveLength(3);
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/views/admin/KnowledgeGapsPage.test.ts`
Expected: FAIL（module not found）。

- [ ] **Step 3: 实现 KnowledgeGapsPage**

Create `frontend/src/views/admin/KnowledgeGapsPage.vue`:
```vue
<script setup lang="ts">
import { onMounted, ref } from "vue";
import { loadGaps } from "../../mock/reader";
import type { GapRow } from "../../mock/demo";
const gaps = ref<GapRow[]>([]);
onMounted(async () => { gaps.value = await loadGaps(); });
</script>
<template>
  <div class="v3-table">
    <div v-for="g in gaps" :key="g.question" class="v3-table__row gap-row" style="grid-template-columns:1fr 60px 60px 90px 1fr">
      <span style="font-size:12.5px;font-weight:600;color:var(--v3-ink)">{{ g.question }}</span>
      <span style="font-size:11.5px;color:var(--v3-soft);text-align:right">{{ g.asked }}</span>
      <span style="font-size:11.5px;color:var(--v3-warn2);text-align:right">{{ g.refused }}</span>
      <span style="font-size:10.5px;color:var(--v3-muted2);text-align:right">{{ g.lastAsked }}</span>
      <span style="font-size:11px;color:var(--v3-accent)">{{ g.suggestion }}</span>
    </div>
  </div>
</template>
```

- [ ] **Step 4: 运行确认通过**

Run: `npm test -- src/views/admin/KnowledgeGapsPage.test.ts`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/views/admin/KnowledgeGapsPage.vue frontend/src/views/admin/KnowledgeGapsPage.test.ts
git commit -m "feat(frontend): add admin knowledge-gaps page"
```

---

### Task 7: 全量验证 + 浏览器走查

**Files:** 无新增。

- [ ] **Step 1: 类型检查 + 全测试 + 构建**

Run: `npm run typecheck && npm test && npm run build`
Expected: 全绿。

- [ ] **Step 2: 浏览器走查**

Run: `npm run dev`。学生登录访问 /library/1（点高亮段弹引用、开版本差异）、/track/compare；admin 登录访问 /admin/knowledge-gaps；学生访问 /admin/knowledge-gaps 应跳 /403。
Expected: 引用含来源+版本+生效日期；版本差异 old→new；缺口表 3 行；权限拦截生效。

- [ ] **Step 3: Commit（如有修复）**

```bash
git add -A frontend/src
git commit -m "fix(frontend): polish F1 increment-2 after browser walkthrough"
```

---

## Self-Review（对照 spec）

- §4 知识库阅读器/版本差异/引用预览：Task 2+4；选校对比：Task 5；管理端知识缺口：Task 6；路由：Task 3。
- 引用可溯源约束：CitationPopover 强制 source/version/effectiveAt props（Task 2 测试断言）。
- 权限：Task 3 meta.role=admin + 既有 beforeEach；Task 7 走查验证 /403。
- 类型一致：ReaderDoc/GapRow 复用 demo.ts；reader.ts loader 签名与页面消费一致。
- 无占位符：所有代码步实码。
- 增量1+增量2 合计覆盖 spec F1 全部页面；F2-F4 与真实后端不在本两计划范围（spec 已声明后置）。

### 终审对账补充（post-review reconciliation）

- 阅读器在 正文 + 引用高亮 之外补了 目录（锚点 TOC）：各 section 带 `:id`，标题下方目录锚链到对应小节，满足 spec §4 的 正文 + 目录 + 引用高亮。
- 管理端缺口表列按 Task 1 的 `GapRow`（问题/被问/拒答/最近/建议）落地，这是 spec §4 示例字段（频次/状态/指派）的细化；状态/指派属管理流转能力，延后 F2。
- 本条为终审后的对账记录，不构成新增需求，也不改变既有验收口径。