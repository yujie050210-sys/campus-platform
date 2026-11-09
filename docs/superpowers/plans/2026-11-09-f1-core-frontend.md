# F1 增量1 · 核心学习页前端 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把已获用户认可的 V3 设计（毕业自查 / 成长赛道三 tab / 校园办事 + 10 项侧栏）落地为可测试的 Vue 前端，mock 先行、后端单点可换。

**Architecture:** 在现有 Vue3+Vite+Pinia 工程内增量新增 V3 样式层与页面，不破坏既有 V4 页面；纯函数规则引擎产出零 token 被动建议；mock/features.ts 提供确定性数据并经 loader 单点 swap 为 api()。

**Tech Stack:** Vue 3.5 SFC(script setup+TS)、Vite 6、Pinia、vue-router 4、lucide-vue-next、Vitest + @vue/test-utils + happy-dom（本计划引入）。

**Spec:** `docs/superpowers/specs/2026-11-09-前端功能层-design.md`

**视觉基准:** 用户优化 pen frame（毕业自查 uPyWO / 考研 z3u0rA / 考证 XBAbe / 校园办事 vrd08）。转代码时以这些 frame 的排版/材质为准；本计划给出对应 CSS 令牌与组件结构。

**增量划分:** 本计划=增量1（核心学习页）。知识库阅读器 / 选校对比 / 版本差异 / 引用预览 / 管理端知识缺口 = 增量2，见配套计划 `docs/superpowers/plans/2026-11-09-f1-knowledge-admin.md`（增量1 完成后编写）。

## Global Constraints

- 视觉唯一基准=用户优化 pen V3 frame；禁止 reintroduce 暖色琥珀或旧 HTML 预览样式。
- 弃用错题本：侧栏/快捷动作不得出现「错题」。
- 色：ink `#20364b`、soft `#496074`、muted `#546b7e`、muted2 `#63798c`、faint `#7e93a6`、accent `#2f72c8`、deep `#22599f`、ok `#2c7a5b`、warn `#96660f`/`#c48f2c`、track `#2e567b17`。
- 材质：白玻璃 linear160 `#ffffffc2→#ffffff5c`；表格 `#ffffffd1→#ffffff7a`；AI tint `#2f72c829→#2f72c814`；主按钮 linear135 `#5c97d8→#2f72c8`。
- 圆角：app24 / sidebar20 / hero·table20 / card16 / nav17 / chip14 / primary18 / step-num6。
- 字阶：hero36 双色(lead=ink、rest=`#7b93a8`)；gauge-num44；H1 19；H2 16；卡名13.5；正文12~12.5；明细11.5；meta10.5；EN9.5。
- 被动建议零 token：规则+检索计算，不轮询不调 LLM；LLM 仅 `OnDemandAIButton` 用户触发一次。
- mock localStorage key verbatim：`campus.frontend-demo.v1`。
- 演示账号：2023001/student123456、2024002/student123456、admin/admin123456；不造真实学籍；阈值标「演示模型」。
- 密钥仅后端 env；前端不持 secret。
- 工作目录：所有前端命令在 `frontend/` 下运行。

---

### Task 1: 测试 infra + 零 token 建议规则引擎

**Files:**
- Modify: `frontend/package.json`（devDeps + scripts.test）
- Create: `frontend/vitest.config.ts`
- Create: `frontend/src/features/suggestion.ts`
- Test: `frontend/src/features/suggestion.test.ts`

**Interfaces:**
- Produces: `computeGap(current:number,target:number):number`；`pickActivities(gap:number,activities:Activity[]):Activity[]`；`buildSecondClassSuggestion(current,target,activities):Suggestion`；types `Activity{id,name,points,month}`、`Suggestion{gap,body,picks}`。

- [ ] **Step 1: 安装测试依赖并加 script**

Run（在 frontend/）:
```bash
npm i -D vitest @vue/test-utils happy-dom
```
修改 `frontend/package.json` scripts 增加：`"test": "vitest run"`。

- [ ] **Step 2: 写 vitest 配置**

Create `frontend/vitest.config.ts`:
```ts
import { defineConfig } from "vitest/config";
import vue from "@vitejs/plugin-vue";

export default defineConfig({
  plugins: [vue()],
  test: { environment: "happy-dom", globals: true },
});
```

- [ ] **Step 3: 写失败测试**

Create `frontend/src/features/suggestion.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { buildSecondClassSuggestion, computeGap, pickActivities, type Activity } from "./suggestion";

const acts: Activity[] = [
  { id: "vol", name: "志愿服务", points: 2, month: "2026-11" },
  { id: "comp", name: "学科竞赛", points: 1.5, month: "2026-11" },
  { id: "lec", name: "讲座", points: 0.5, month: "2026-11" },
];

describe("suggestion rule engine (zero token)", () => {
  it("computeGap subtracts and clamps at 0", () => {
    expect(computeGap(6.5, 10)).toBe(3.5);
    expect(computeGap(12, 10)).toBe(0);
  });
  it("pickActivities greedily covers the gap with fewest picks", () => {
    expect(pickActivities(3.5, acts).map((a) => a.id)).toEqual(["vol", "comp"]);
    expect(pickActivities(0, acts)).toEqual([]);
  });
  it("buildSecondClassSuggestion composes deterministic body", () => {
    const s = buildSecondClassSuggestion(6.5, 10, acts);
    expect(s.gap).toBe(3.5);
    expect(s.body).toContain("3.5");
    expect(s.body).toContain("志愿服务");
    expect(s.picks).toHaveLength(2);
  });
});
```

- [ ] **Step 4: 运行确认失败**

Run: `npm test -- src/features/suggestion.test.ts`
Expected: FAIL（Cannot find module './suggestion'）。

- [ ] **Step 5: 实现规则引擎**

Create `frontend/src/features/suggestion.ts`:
```ts
export type Activity = { id: string; name: string; points: number; month: string };
export type Suggestion = { gap: number; body: string; picks: Activity[] };

const round1 = (n: number) => Math.round(n * 10) / 10;

export function computeGap(current: number, target: number): number {
  return Math.max(0, round1(target - current));
}

export function pickActivities(gap: number, activities: Activity[]): Activity[] {
  if (gap <= 0) return [];
  const sorted = [...activities].sort((a, b) => b.points - a.points);
  const picks: Activity[] = [];
  let sum = 0;
  for (const a of sorted) {
    if (sum >= gap) break;
    picks.push(a);
    sum = round1(sum + a.points);
  }
  return picks;
}

export function buildSecondClassSuggestion(current: number, target: number, activities: Activity[]): Suggestion {
  const gap = computeGap(current, target);
  const picks = pickActivities(gap, activities);
  const body =
    gap <= 0
      ? "第二课堂已达标，保持即可。"
      : `第二课堂还差 ${gap} 分。本月可参加${picks.map((p) => `${p.name}（+${p.points}）`).join(" 与 ")}，建议优先补齐。`;
  return { gap, body, picks };
}
```

- [ ] **Step 6: 运行确认通过**

Run: `npm test -- src/features/suggestion.test.ts`
Expected: PASS（3 tests）。

- [ ] **Step 7: Commit**

```bash
git add frontend/package.json frontend/package-lock.json frontend/vitest.config.ts frontend/src/features/suggestion.ts frontend/src/features/suggestion.test.ts
git commit -m "feat(frontend): add vitest infra and zero-token suggestion rule engine"
```

---

### Task 2: 确定性 mock 特征数据 + 可换 loader

**Files:**
- Create: `frontend/src/mock/features.ts`
- Test: `frontend/src/mock/features.test.ts`

**Interfaces:**
- Consumes: 无（自包含）。
- Produces: types `GraduationItem{key,name,detail,current,target,status,sourceRef}`、`GraduationSummary{credits,gpa,secondClass,items}`；`TrackSubject{code,name,scope,progress,source}`；`CertTarget{name,tag,scope,progress,ddl,btn}`；`ServiceCategory{icon,name,det,tag}`、`ServiceStep{name,det,meta,state}`；consts `demoGraduation,demoKaoyan,demoCompetition,demoCert,demoServices`；loaders `loadGraduation(),loadKaoyan(),loadCompetition(),loadCert(),loadServices()` 返回 `Promise<T>`（内部 `Promise.resolve(structuredClone(const))`，后端就绪改 `api()`）。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/mock/features.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { demoGraduation, loadGraduation, loadCert, demoServices } from "./features";

describe("mock features determinism", () => {
  it("loader returns stable deep-equal data", async () => {
    const a = await loadGraduation();
    const b = await loadGraduation();
    expect(a).toEqual(b);
    expect(a).toEqual(demoGraduation);
  });
  it("graduation has 8 requirement items with sourceRef", () => {
    expect(demoGraduation.items).toHaveLength(8);
    expect(demoGraduation.items.every((i) => i.sourceRef.length > 0)).toBe(true);
  });
  it("cert and services shapes present", async () => {
    const cert = await loadCert();
    expect(cert.targets.length).toBeGreaterThan(0);
    expect(demoServices.categories).toHaveLength(8);
    expect(demoServices.flow.steps).toHaveLength(4);
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/mock/features.test.ts`
Expected: FAIL（module not found）。

- [ ] **Step 3: 实现 mock features**

Create `frontend/src/mock/features.ts`（确定性字面量；此处给核心结构，字段值照 pen frame）：
```ts
export type GraduationItem = { key: string; name: string; detail: string; current: string; target: string; status: "ok" | "doing" | "todo"; sourceRef: string };
export type GraduationSummary = { credits: [number, number]; gpa: [number, number]; secondClass: [number, number]; items: GraduationItem[] };
export type TrackSubject = { code: string; name: string; scope: string; progress: number; source: string };
export type CertTarget = { name: string; tag: string; scope: string; progress: number; ddl: string; btn: string };
export type ServiceCategory = { icon: string; name: string; det: string; tag: string };
export type ServiceStep = { name: string; det: string; meta: string; state: "done" | "cur" | "todo" };

export const demoGraduation: GraduationSummary = {
  credits: [112, 160], gpa: [2.8, 2.0], secondClass: [6.5, 10],
  items: [
    { key: "credits", name: "总学分", detail: "培养方案要求 ≥ 160 学分", current: "112 / 160", target: "160", status: "doing", sourceRef: "学籍管理规定 v1" },
    { key: "gpa", name: "学分绩点（GPA）", detail: "学位授予要求 ≥ 2.0", current: "2.8 / 2.0", target: "2.0", status: "ok", sourceRef: "学位授予细则 v2" },
    { key: "second", name: "第二课堂学分", detail: "素质拓展要求 ≥ 10 分", current: "6.5 / 10", target: "10", status: "doing", sourceRef: "学籍管理规定 v1" },
    { key: "pe", name: "体质健康测试", detail: "毕业要求 ≥ 50 分", current: "62 / 50", target: "50", status: "ok", sourceRef: "学籍管理规定 v1" },
    { key: "required", name: "必修课程", detail: "全部必修课程考核合格", current: "已通过", target: "合格", status: "ok", sourceRef: "培养方案 2023" },
    { key: "thesis", name: "毕业设计（论文）", detail: "完成并通过答辩", current: "待完成", target: "答辩", status: "todo", sourceRef: "培养方案 2023" },
    { key: "discipline", name: "纪律处分", detail: "无未解除的处分", current: "无", target: "无", status: "ok", sourceRef: "学籍管理规定 v1" },
    { key: "english", name: "学位外语", detail: "CET-4 ≥ 425", current: "468 / 425", target: "425", status: "ok", sourceRef: "学位授予细则 v2" },
  ],
};
export const demoKaoyan = { school: "重庆大学", major: "计算机科学与技术 · 学硕", days: 47, progress: 38, done: 14, total: 36,
  subjects: [
    { code: "101", name: "思想政治理论", scope: "全国统考 · 马原 / 毛中特 / 史纲 / 思修", progress: 45, source: "统考大纲" },
    { code: "201", name: "英语（一）", scope: "全国统考 · 阅读 / 写作 / 翻译 / 完型", progress: 52, source: "统考大纲" },
    { code: "301", name: "数学（一）", scope: "全国统考 · 高数 / 线代 / 概率论", progress: 30, source: "统考大纲" },
    { code: "408", name: "计算机学科专业基础", scope: "目标院校选定 · 数据结构 / 计组 / OS / 网络", progress: 26, source: "重大招生目录" },
  ] as TrackSubject[] };
export const demoCompetition = { days: 86, progress: 45, done: 5, total: 12,
  competitions: [
    { name: "蓝桥杯 · 软件类", level: "国家级", meta: "算法 / 编程 · 个人赛", match: 92, ddl: "报名截止 12-20", joined: true },
    { name: "全国大学生数学建模", level: "国家级", meta: "建模 / 论文 · 3 人组队", match: 88, ddl: "校选报名 03-01", joined: true },
    { name: "天池 · 大数据竞赛", level: "企业级", meta: "数据挖掘 / ML · 线上", match: 85, ddl: "滚动报名", joined: false },
    { name: "互联网+ 创新创业", level: "国家级", meta: "项目 / 路演 · 团队", match: 70, ddl: "校赛 05-10", joined: false },
  ] };
export const demoCert = { days: 33, progress: 60, done: 18, total: 30, streak: 12, heat: [2, 3, 1, 3, 2, 3, 1],
  targets: [
    { name: "大学英语六级 CET-6", tag: "进行中", scope: "听力 / 阅读 / 写作 / 翻译 · 12-12 笔试", progress: 60, ddl: "33 天后笔试", btn: "今日打卡" },
    { name: "计算机等级 · 二级", tag: "已通过", scope: "Python 程序设计 · 2025-09 获证", progress: 100, ddl: "证书已入库", btn: "查看证书" },
    { name: "软考 · 软件设计师", tag: "计划中", scope: "中级 · 2027-05 · 与专业课互补", progress: 0, ddl: "2027-05", btn: "制定计划" },
    { name: "雅思 IELTS", tag: "计划中", scope: "学术类 · 目标 6.5 · 交换 / 保研加分", progress: 0, ddl: "待定", btn: "制定计划" },
  ] as CertTarget[],
  checks: [ { name: "听力 1 套（真题 2025-06）", meta: "25 min", done: true }, { name: "阅读 2 篇（长篇匹配 + 仔细）", meta: "30 min", done: true }, { name: "单词 100（核心词 List 12）", meta: "20 min", done: false }, { name: "翻译 1 段 + 对照复盘", meta: "15 min", done: false } ] };
export const demoServices = {
  categories: [
    { icon: "calendar", name: "请假销假", det: "病假 / 事假审批与销假", tag: "线上" },
    { icon: "file-text", name: "在读证明", det: "中英文在读证明开具", tag: "线上+自助" },
    { icon: "printer", name: "成绩单打印", det: "中文 / 英文成绩单", tag: "线上+自助" },
    { icon: "receipt", name: "费用报销", det: "医保 / 活动经费报销", tag: "线下" },
    { icon: "credit-card", name: "补办学生证", det: "遗失补办 / 火车优惠卡", tag: "线上+线下" },
    { icon: "wrench", name: "宿舍报修", det: "水电 / 家具 / 网络报修", tag: "线上" },
    { icon: "map-pin", name: "户口迁移", det: "迁入 / 迁出办理", tag: "线下" },
    { icon: "award", name: "奖学金申请", det: "评优评奖申报与公示", tag: "线上" },
  ] as ServiceCategory[],
  flow: { name: "开具在读证明（中文）", sourceRef: "教务处办事指南 v2", steps: [
    { name: "登录教务系统提交申请", det: "进入「证明开具」模块，选择在读证明并填写用途。", meta: "线上 · 需统一身份认证", state: "done" },
    { name: "学院教务审核", det: "辅导员 / 教务秘书在线审核学籍状态。", meta: "1-2 工作日 · 审核中短信通知", state: "cur" },
    { name: "自助打印终端取件", det: "审核通过后到自助终端刷身份证打印，自动加盖教务公章。", meta: "行政楼 1 楼大厅 · 工作日 8:30-17:30", state: "todo" },
    { name: "完成 · 英文版另申请", det: "英文版需教务处人工盖章，另走翻译审核流程。", meta: "英文版 +2 工作日", state: "todo" },
  ] as ServiceStep[] },
  cases: [ { name: "在读证明（中文）", state: "审核中" }, { name: "请假 3 天（事假）", state: "已办结" }, { name: "活动经费报销", state: "待提交" } ] };

const clone = <T>(v: T): Promise<T> => Promise.resolve(structuredClone(v));
export const loadGraduation = () => clone(demoGraduation);
export const loadKaoyan = () => clone(demoKaoyan);
export const loadCompetition = () => clone(demoCompetition);
export const loadCert = () => clone(demoCert);
export const loadServices = () => clone(demoServices);
```

- [ ] **Step 4: 运行确认通过**

Run: `npm test -- src/mock/features.test.ts`
Expected: PASS（3 tests）。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/mock/features.ts frontend/src/mock/features.test.ts
git commit -m "feat(frontend): add deterministic F1 mock feature data with swappable loaders"
```

---

### Task 3: V3 样式层 + 共享 primitives

**Files:**
- Create: `frontend/src/styles/v3.css`
- Modify: `frontend/src/main.ts`（import "./styles/v3.css" 在 v4.css 之后）
- Create: `frontend/src/components/v3/SegmentGauge.vue`、`CiteChip.vue`、`StepList.vue`、`ComputedSuggestionCard.vue`
- Test: `frontend/src/components/v3/v3.test.ts`

**Interfaces:**
- Produces: `SegmentGauge` props `{value:number,label:string,count:string,note?:string}`（8 段，filled=round(value/100*8)）；`CiteChip` props `{text:string}`；`StepList` props `{steps:{name,det,meta?,state}[]}`；`ComputedSuggestionCard` props `{title?:string,body:string,button:string}` emits `action`。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/components/v3/v3.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import SegmentGauge from "./SegmentGauge.vue";
import ComputedSuggestionCard from "./ComputedSuggestionCard.vue";

describe("v3 primitives", () => {
  it("SegmentGauge renders 8 segments with filled count", () => {
    const w = mount(SegmentGauge, { props: { value: 38, label: "复习进度", count: "14 / 36" } });
    expect(w.findAll(".v3-gauge__seg")).toHaveLength(8);
    expect(w.findAll(".v3-gauge__seg.is-on")).toHaveLength(3);
    expect(w.text()).toContain("38");
  });
  it("ComputedSuggestionCard shows body and emits action on button", async () => {
    const w = mount(ComputedSuggestionCard, { props: { body: "还差 3.5 分", button: "生成补齐计划" } });
    expect(w.text()).toContain("还差 3.5 分");
    await w.find("button").trigger("click");
    expect(w.emitted("action")).toHaveLength(1);
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/components/v3/v3.test.ts`
Expected: FAIL（components not found）。

- [ ] **Step 3: 实现 v3.css（令牌+母题）**

Create `frontend/src/styles/v3.css`:
```css
:root {
  --v3-ink:#20364b; --v3-soft:#496074; --v3-muted:#546b7e; --v3-muted2:#63798c; --v3-faint:#7e93a6;
  --v3-accent:#2f72c8; --v3-deep:#22599f; --v3-ok:#2c7a5b; --v3-warn:#96660f; --v3-warn2:#c48f2c; --v3-track:#2e567b17;
  --v3-glass:linear-gradient(160deg,#ffffffc2,#ffffff5c);
  --v3-table:linear-gradient(160deg,#ffffffd1,#ffffff7a);
  --v3-tint:linear-gradient(160deg,#2f72c829,#2f72c814);
  --v3-primary:linear-gradient(135deg,#5c97d8,#2f72c8);
  --v3-r-card:16px; --v3-r-panel:20px; --v3-r-chip:14px; --v3-r-num:6px;
}
.v3-hero{display:flex;gap:24px;padding:26px;border-radius:var(--v3-r-panel);background:var(--v3-glass);align-items:center;}
.v3-hero__lead{font-size:36px;font-weight:700;color:var(--v3-ink);}
.v3-hero__rest{font-size:36px;font-weight:700;color:#7b93a8;}
.v3-chip{display:inline-flex;gap:6px;align-items:center;height:28px;padding:0 12px;border-radius:var(--v3-r-chip);background:#ffffff59;font-size:11.5px;color:#4a6274;}
.v3-card{border-radius:var(--v3-r-card);background:var(--v3-glass);padding:14px;}
.v3-table{border-radius:var(--v3-r-panel);background:var(--v3-table);overflow:hidden;}
.v3-table__row{display:grid;grid-template-columns:1fr 190px 86px;gap:12px;align-items:center;height:64px;padding:0 16px;border-bottom:1px solid #ffffff8c;}
.v3-table__row:last-child{border-bottom:0;}
.v3-btn{display:inline-flex;gap:7px;align-items:center;height:36px;padding:0 18px;border:0;border-radius:18px;background:var(--v3-primary);color:#fff;font-size:12.5px;font-weight:600;cursor:pointer;}
.v3-gauge{display:flex;flex-direction:column;align-items:center;width:190px;}
.v3-gauge__num{font-size:44px;font-weight:700;color:var(--v3-ink);}
.v3-gauge__segs{display:flex;gap:3px;width:190px;height:5px;}
.v3-gauge__seg{flex:1;height:5px;border-radius:2px;background:var(--v3-track);}
.v3-gauge__seg.is-on{background:var(--v3-accent);}
.v3-stepnum{width:20px;height:20px;border-radius:var(--v3-r-num);display:flex;align-items:center;justify-content:center;font-size:9.5px;font-weight:600;}
.v3-stepnum.done{background:#e6f2ec;color:var(--v3-ok);}
.v3-stepnum.cur{background:var(--v3-accent);color:#fff;}
.v3-stepnum.todo{background:#f1f4f8;color:var(--v3-muted2);}
.v3-cite{display:inline-flex;gap:5px;align-items:center;padding:2px 9px;border-radius:99px;background:#ffffff80;font-size:9.5px;color:var(--v3-soft);}
.v3-suggest{display:flex;flex-direction:column;gap:10px;padding:16px;border-radius:var(--v3-r-card);background:var(--v3-tint);}
```

- [ ] **Step 4: 实现 primitives**

Create `frontend/src/components/v3/SegmentGauge.vue`:
```vue
<script setup lang="ts">
import { computed } from "vue";
const props = defineProps<{ value: number; label: string; count: string; note?: string }>();
const filled = computed(() => Math.round((Math.min(100, Math.max(0, props.value)) / 100) * 8));
</script>
<template>
  <div class="v3-gauge">
    <span style="font-size:10.5px;color:var(--v3-muted)">{{ label }}</span>
    <span class="v3-gauge__num">{{ value }}<small style="font-size:17px;color:#4a6274">%</small></span>
    <div class="v3-gauge__segs"><span v-for="i in 8" :key="i" class="v3-gauge__seg" :class="{ 'is-on': i <= filled }" /></div>
    <span style="font-size:12.5px;font-weight:600;color:var(--v3-ink)">{{ count }}</span>
    <span v-if="note" style="font-size:10.5px;color:var(--v3-muted2)">{{ note }}</span>
  </div>
</template>
```
Create `frontend/src/components/v3/CiteChip.vue`:
```vue
<script setup lang="ts">
import { FileText } from "lucide-vue-next";
defineProps<{ text: string }>();
</script>
<template><span class="v3-cite"><FileText :size="11" />{{ text }}</span></template>
```
Create `frontend/src/components/v3/StepList.vue`:
```vue
<script setup lang="ts">
import { Check } from "lucide-vue-next";
defineProps<{ steps: { name: string; det: string; meta?: string; state: "done" | "cur" | "todo" }[] }>();
</script>
<template>
  <div style="display:flex;flex-direction:column;gap:14px">
    <div v-for="(s, i) in steps" :key="s.name" style="display:flex;gap:12px;align-items:flex-start">
      <span class="v3-stepnum" :class="s.state"><Check v-if="s.state === 'done'" :size="11" /><template v-else>{{ i + 1 }}</template></span>
      <span style="flex:1;display:flex;flex-direction:column;gap:2px">
        <span style="font-size:12.5px;font-weight:600" :style="{ color: s.state === 'cur' ? 'var(--v3-ink)' : 'var(--v3-soft)' }">{{ s.name }}</span>
        <span style="font-size:11.5px;color:var(--v3-muted)">{{ s.det }}</span>
        <span v-if="s.meta" style="font-size:10px;color:var(--v3-muted2)">{{ s.meta }}</span>
      </span>
    </div>
  </div>
</template>
```
Create `frontend/src/components/v3/ComputedSuggestionCard.vue`:
```vue
<script setup lang="ts">
import { Sparkles } from "lucide-vue-next";
defineProps<{ title?: string; body: string; button: string }>();
const emit = defineEmits<{ action: [] }>();
</script>
<template>
  <div class="v3-suggest">
    <span style="display:flex;gap:7px;align-items:center;font-size:12.5px;font-weight:600;color:var(--v3-deep)"><Sparkles :size="13" />{{ title || "AI 建议" }}</span>
    <span style="font-size:12px;color:var(--v3-soft);line-height:1.6">{{ body }}</span>
    <button type="button" style="height:32px;border:0;border-radius:16px;background:#ffffffcc;color:var(--v3-accent);font-size:12px;font-weight:600;cursor:pointer" @click="emit('action')">{{ button }}</button>
  </div>
</template>
```

- [ ] **Step 5: 挂接样式并运行测试**

Modify `frontend/src/main.ts`: 在 `import "./styles/v4.css";` 后加 `import "./styles/v3.css";`。
Run: `npm test -- src/components/v3/v3.test.ts`
Expected: PASS（2 tests）。

- [ ] **Step 6: Commit**

```bash
git add frontend/src/styles/v3.css frontend/src/main.ts frontend/src/components/v3/
git commit -m "feat(frontend): add V3 style layer and shared gauge/cite/step/suggestion primitives"
```

---

### Task 4: 10 项分组侧栏配置 + AppShell 接接

**Files:**
- Create: `frontend/src/components/nav.ts`
- Test: `frontend/src/components/nav.test.ts`
- Modify: `frontend/src/components/AppShell.vue`（studentNav 改读 nav.ts 分组；quickActions 移除「错题」；底部加 Week Card）

**Interfaces:**
- Produces: `studentNavGroups: {label:string,en:string,items:NavItem[]}[]`（学习组 5 + 我的组 5 = 10）；`NavItem{label,to,icon}`。AppShell 消费。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/components/nav.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { studentNavGroups } from "./nav";

describe("student nav IA", () => {
  it("has two groups totalling 10 items", () => {
    expect(studentNavGroups.map((g) => g.label)).toEqual(["学习", "我的"]);
    expect(studentNavGroups.flatMap((g) => g.items)).toHaveLength(10);
  });
  it("includes track/services/graduation and no mistake-book", () => {
    const tos = studentNavGroups.flatMap((g) => g.items.map((i) => i.to));
    expect(tos).toContain("/track");
    expect(tos).toContain("/services");
    expect(tos).toContain("/graduation");
    expect(studentNavGroups.flatMap((g) => g.items.map((i) => i.label))).not.toContain("错题");
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/components/nav.test.ts`
Expected: FAIL（module not found）。

- [ ] **Step 3: 实现 nav.ts**

Create `frontend/src/components/nav.ts`:
```ts
import type { Component } from "vue";
import { CalendarCheck2, CalendarRange, ListChecks, BookOpen, Sparkles, GraduationCap, Target, Stamp, MessagesSquare, LineChart } from "lucide-vue-next";
export type NavItem = { label: string; to: string; icon: Component };
export const studentNavGroups: { label: string; en: string; items: NavItem[] }[] = [
  { label: "学习", en: "SPACE", items: [
    { label: "今日学习", to: "/today", icon: CalendarCheck2 },
    { label: "一周安排", to: "/schedule", icon: CalendarRange },
    { label: "学习计划", to: "/plans", icon: ListChecks },
    { label: "知识库", to: "/library", icon: BookOpen },
    { label: "AI 助手", to: "/assistant", icon: Sparkles },
  ] },
  { label: "我的", en: "MINE", items: [
    { label: "毕业自查", to: "/graduation", icon: GraduationCap },
    { label: "成长赛道", to: "/track", icon: Target },
    { label: "校园办事", to: "/services", icon: Stamp },
    { label: "学习社区", to: "/community", icon: MessagesSquare },
    { label: "学习记录", to: "/insights", icon: LineChart },
  ] },
];
```

- [ ] **Step 4: 运行确认通过**

Run: `npm test -- src/components/nav.test.ts`
Expected: PASS（2 tests）。

- [ ] **Step 5: AppShell 接分组导航**

Modify `frontend/src/components/AppShell.vue`：

script 区：加 `import { studentNavGroups } from "./nav";`；删除本地 `const studentNav: NavItem[] = [...]`；quickActions 删除 `{ label: "错题", to: "/insights", icon: BookX }` 一项（并移除 BookX import）；`nav` computed 改为：
```ts
const nav = computed<NavItem[]>(() => {
  if (auth.isAdmin) return adminNav;
  return studentNavGroups.flatMap((g) => g.items).map((item) =>
    item.to === "/plans" ? { ...item, badge: planLines.value.length || undefined } : item,
  );
});
```
template 导航区：把原来单个 `<nav class="nav-group"> v-for nav` 替换为「admin 单组 / student 分组」：
```html
<nav v-if="auth.isAdmin" class="nav-group">
  <RouterLink v-for="item in nav" :key="item.to" :to="item.to" class="nav-item" :class="{ 'is-active': isActive(item.to) }">
    <span class="nav-item__icon"><component :is="item.icon" :size="16" /></span>
    <span class="nav-item__label">{{ item.label }}</span>
  </RouterLink>
</nav>
<template v-else>
  <template v-for="g in studentNavGroups" :key="g.label">
    <p class="nav-label">{{ g.label }} <span class="nav-label__en">{{ g.en }}</span></p>
    <nav class="nav-group">
      <RouterLink v-for="item in g.items" :key="item.to" :to="item.to" class="nav-item" :class="{ 'is-active': isActive(item.to) }">
        <span class="nav-item__icon"><component :is="item.icon" :size="16" /></span>
        <span class="nav-item__label">{{ item.label }}</span>
        <span class="nav-item__spacer" />
        <span v-if="isActive(item.to)" class="nav-item__dot" />
      </RouterLink>
    </nav>
  </template>
</template>
```
底部 `.mileage` 块内容替换为 Week Card 三行 + track（保留 mileage 数据源与类名）：
```html
<div class="mileage">
  <div class="mileage__head"><span>本周专注</span><span class="mileage__pct">{{ weekMinutes }} min</span></div>
  <div class="mileage__head"><span>待办事项</span><span class="mileage__pct">{{ planLines.length }}</span></div>
  <div class="mileage__head"><span>学期进度</span><span class="mileage__pct">{{ mileagePct }}%</span></div>
  <div class="mileage__track"><span class="mileage__bar" :style="{ transform: `scaleX(${mileageBar})` }" /></div>
</div>
```

- [ ] **Step 6: 类型检查 + 测试全跑**

Run: `npm run typecheck && npm test`
Expected: 无类型错误；全部测试 PASS。

- [ ] **Step 7: Commit**

```bash
git add frontend/src/components/nav.ts frontend/src/components/nav.test.ts frontend/src/components/AppShell.vue
git commit -m "feat(frontend): regroup student sidebar into 10 items and drop mistake-book entry"
```

---

### Task 5: 增量1 路由

**Files:**
- Modify: `frontend/src/router/index.ts`
- Test: `frontend/src/router/router.test.ts`

**Interfaces:**
- Produces: routes `graduation:/graduation`、`track:/track`、`services:/services`（meta.role student + title）。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/router/router.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { router } from "./index";

describe("F1 increment-1 routes", () => {
  it("resolves graduation/track/services", () => {
    expect(router.resolve("/graduation").name).toBe("graduation");
    expect(router.resolve("/track").name).toBe("track");
    expect(router.resolve("/services").name).toBe("services");
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/router/router.test.ts`
Expected: FAIL（name undefined / no match）。

- [ ] **Step 3: 加路由**

Modify `frontend/src/router/index.ts` children 内（insights 之后）加：
```ts
{ path: "graduation", name: "graduation", component: () => import("../views/GraduationPage.vue"), meta: { role: "student", title: "毕业自查", rail: true } },
{ path: "track", name: "track", component: () => import("../views/TrackPage.vue"), meta: { role: "student", title: "成长赛道", rail: true } },
{ path: "services", name: "services", component: () => import("../views/ServicesPage.vue"), meta: { role: "student", title: "校园办事", rail: true } },
```
（视图文件在 Task 6-8 创建；本步先加路由会导致 typecheck 暂报缺模块，属预期，Task 6-8 补齐后转绿。）

- [ ] **Step 4: Commit（路由+测试，视图待后续任务）**

```bash
git add frontend/src/router/index.ts frontend/src/router/router.test.ts
git commit -m "feat(frontend): register graduation/track/services routes"
```

---

### Task 6: GraduationPage（毕业自查）

**Files:**
- Create: `frontend/src/views/GraduationPage.vue`
- Test: `frontend/src/views/GraduationPage.test.ts`

**Interfaces:**
- Consumes: `loadGraduation`、`buildSecondClassSuggestion`、`SegmentGauge`、`CiteChip`、`ComputedSuggestionCard`、`StepList`。
- Produces: 默认导出 SFC；rail 通过 Teleport `#app-rail` 注入（流程/依据/建议卡）。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/views/GraduationPage.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import GraduationPage from "./GraduationPage.vue";

describe("GraduationPage", () => {
  it("renders headline, 8 requirement rows and suggestion", async () => {
    const w = mount(GraduationPage, { global: { stubs: { Teleport: true, RouterLink: true } } });
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("毕业");
    expect(w.findAll(".v3-table__row")).toHaveLength(8);
    expect(w.text()).toContain("3.5");
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/views/GraduationPage.test.ts`
Expected: FAIL（module not found）。

- [ ] **Step 3: 实现 GraduationPage**

Create `frontend/src/views/GraduationPage.vue`（结构照 pen uPyWO：Hero 双色+chips+gauge；表格 8 行+状态文字+CiteChip；rail Teleport 流程/依据/ComputedSuggestionCard）：
```vue
<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { loadGraduation, type GraduationSummary } from "../mock/features";
import { buildSecondClassSuggestion, type Activity } from "../features/suggestion";
import SegmentGauge from "../components/v3/SegmentGauge.vue";
import CiteChip from "../components/v3/CiteChip.vue";
import StepList from "../components/v3/StepList.vue";
import ComputedSuggestionCard from "../components/v3/ComputedSuggestionCard.vue";
const data = ref<GraduationSummary | null>(null);
onMounted(async () => { data.value = await loadGraduation(); });
const acts: Activity[] = [ { id: "vol", name: "志愿服务", points: 2, month: "2026-11" }, { id: "comp", name: "学科竞赛", points: 1.5, month: "2026-11" } ];
const suggestion = computed(() => data.value ? buildSecondClassSuggestion(data.value.secondClass[0], data.value.secondClass[1], acts) : null);
const pct = computed(() => data.value ? Math.round((data.value.items.filter((i) => i.status === "ok").length / data.value.items.length) * 100) : 0);
const statusColor = (s: string) => s === "ok" ? "var(--v3-ok)" : s === "doing" ? "var(--v3-warn2)" : "var(--v3-muted2)";
const statusText = (s: string) => s === "ok" ? "达标" : s === "doing" ? "进行中" : "待完成";
const flow = [ { name: "自查学分与绩点", det: "", state: "done" as const }, { name: "补齐第二课堂学分", det: "", state: "cur" as const }, { name: "完成毕业设计（论文）", det: "", state: "todo" as const }, { name: "毕业资格预审", det: "", state: "todo" as const }, { name: "领取毕业证与学位证", det: "", state: "todo" as const } ];
</script>
<template>
  <div v-if="data" style="display:flex;flex-direction:column;gap:22px">
    <div class="v3-hero">
      <div style="flex:1;display:flex;flex-direction:column;gap:13px">
        <span style="font-size:10.5px;font-weight:600;color:#4a6274">毕业进度总览 <span style="color:var(--v3-muted2)">GRADUATION</span></span>
        <span><span class="v3-hero__lead">还差 {{ data.items.filter(i => i.status !== "ok").length }} 项</span><span class="v3-hero__rest"> 达成毕业要求</span></span>
        <span style="display:flex;gap:8px">
          <span class="v3-chip">总学分 <b style="color:var(--v3-warn)">{{ data.credits[0] }}/{{ data.credits[1] }}</b></span>
          <span class="v3-chip">第二课堂 <b style="color:var(--v3-warn)">{{ data.secondClass[0] }}/{{ data.secondClass[1] }}</b></span>
        </span>
      </div>
      <SegmentGauge :value="pct" label="达标进度" :count="`${data.items.filter(i => i.status === 'ok').length} / ${data.items.length} 项达标`" />
    </div>
    <div class="v3-table">
      <div v-for="i in data.items" :key="i.key" class="v3-table__row">
        <span><span style="display:block;font-size:13.5px;font-weight:600;color:var(--v3-ink)">{{ i.name }}</span><span style="font-size:11.5px;color:var(--v3-muted)">{{ i.detail }}</span></span>
        <span style="font-size:11.5px;color:var(--v3-soft);text-align:right">{{ i.current }}</span>
        <span style="font-size:11.5px;font-weight:600" :style="{ color: statusColor(i.status) }">{{ statusText(i.status) }}</span>
      </div>
    </div>
    <Teleport to="#app-rail">
      <div style="display:flex;flex-direction:column;gap:16px">
        <div class="v3-card"><StepList :steps="flow" /></div>
        <ComputedSuggestionCard v-if="suggestion" :body="suggestion.body" button="生成补齐计划" @action="$router.push('/assistant')" />
      </div>
    </Teleport>
  </div>
</template>
```

- [ ] **Step 4: 运行确认通过**

Run: `npm test -- src/views/GraduationPage.test.ts`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/views/GraduationPage.vue frontend/src/views/GraduationPage.test.ts
git commit -m "feat(frontend): add graduation self-check page from approved V3 design"
```

---

### Task 7: TrackPage hub + 三 tab panels

**Files:**
- Create: `frontend/src/views/TrackPage.vue`、`frontend/src/views/track/KaoyanPanel.vue`、`CompetitionPanel.vue`、`CertPanel.vue`
- Test: `frontend/src/views/TrackPage.test.ts`

**Interfaces:**
- Consumes: `loadKaoyan/loadCompetition/loadCert`、`SegmentGauge`、`ComputedSuggestionCard`。
- Produces: TrackPage 读 `route.query.tab`（kaoyan|competition|cert，默认 kaoyan），分段切换写 query；panels 默认导出。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/views/TrackPage.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import { createRouter, createMemoryHistory } from "vue-router";
import TrackPage from "./TrackPage.vue";

const router = createRouter({ history: createMemoryHistory(), routes: [{ path: "/track", name: "track", component: TrackPage }] });

describe("TrackPage hub", () => {
  it("defaults to kaoyan and switches to cert via query", async () => {
    router.push("/track"); await router.isReady();
    const w = mount(TrackPage, { global: { plugins: [router], stubs: { Teleport: true } } });
    await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("考研");
    await router.push("/track?tab=cert"); await new Promise((r) => setTimeout(r, 0));
    expect(w.text()).toContain("CET-6");
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/views/TrackPage.test.ts`
Expected: FAIL（module not found）。

- [ ] **Step 3: 实现 TrackPage + panels**

Create `frontend/src/views/TrackPage.vue`:
```vue
<script setup lang="ts">
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import KaoyanPanel from "./track/KaoyanPanel.vue";
import CompetitionPanel from "./track/CompetitionPanel.vue";
import CertPanel from "./track/CertPanel.vue";
const route = useRoute(); const router = useRouter();
const tab = computed(() => (["kaoyan", "competition", "cert"].includes(String(route.query.tab)) ? String(route.query.tab) : "kaoyan"));
const tabs = [ { key: "kaoyan", label: "考研" }, { key: "competition", label: "竞赛" }, { key: "cert", label: "考证" } ];
</script>
<template>
  <div style="display:flex;flex-direction:column;gap:18px">
    <div style="display:flex;gap:4px;padding:4px;border-radius:14px;background:#ffffff59;width:max-content">
      <button v-for="t in tabs" :key="t.key" type="button" @click="router.push({ query: { tab: t.key } })"
        :style="{ height: '32px', padding: '0 14px', border: 0, borderRadius: '10px', fontSize: '12px', cursor: 'pointer', background: tab === t.key ? 'var(--v3-primary)' : 'transparent', color: tab === t.key ? '#fff' : 'var(--v3-soft)', fontWeight: tab === t.key ? 600 : 400 }">{{ t.label }}</button>
      <button type="button" disabled style="height:32px;padding:0 14px;border:0;background:transparent;color:var(--v3-faint);font-size:12px">保研 · 待开放</button>
      <button type="button" disabled style="height:32px;padding:0 14px;border:0;background:transparent;color:var(--v3-faint);font-size:12px">就业 · 待开放</button>
    </div>
    <KaoyanPanel v-if="tab === 'kaoyan'" />
    <CompetitionPanel v-else-if="tab === 'competition'" />
    <CertPanel v-else />
  </div>
</template>
```
Create `frontend/src/views/track/KaoyanPanel.vue`（Hero 倒计时+gauge；科目 2×2 卡；时间线；rail 目标院校）：
```vue
<script setup lang="ts">
import { onMounted, ref } from "vue";
import { loadKaoyan } from "../../mock/features";
import SegmentGauge from "../../components/v3/SegmentGauge.vue";
import StepList from "../../components/v3/StepList.vue";
const d = ref<Awaited<ReturnType<typeof loadKaoyan>> | null>(null);
onMounted(async () => { d.value = await loadKaoyan(); });
const road = [ { name: "基础阶段", det: "教材过一遍 + 基础笔记", state: "done" as const }, { name: "强化阶段", det: "专题突破 + 习题册", state: "done" as const }, { name: "真题阶段", det: "近 15 年真题套卷 + 错题归因", state: "cur" as const }, { name: "冲刺阶段", det: "模拟卷 + 背诵押题", state: "todo" as const } ];
</script>
<template>
  <div v-if="d" style="display:flex;flex-direction:column;gap:18px">
    <div class="v3-hero">
      <div style="flex:1"><span class="v3-hero__lead">{{ d.days }} 天</span><span class="v3-hero__rest"> 后初试 · {{ d.school }}</span></div>
      <SegmentGauge :value="d.progress" label="复习进度" :count="`${d.done} / ${d.total} 任务完成`" />
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
      <div v-for="s in d.subjects" :key="s.code" class="v3-card">
        <span style="display:flex;gap:8px;align-items:center"><b style="padding:0 7px;height:20px;border-radius:6px;background:#2f72c81f;color:var(--v3-accent);font-size:9px">{{ s.code }}</b><span style="font-size:13.5px;font-weight:600;color:var(--v3-ink)">{{ s.name }}</span></span>
        <span style="display:block;font-size:11.5px;color:var(--v3-muted);margin-top:6px">{{ s.scope }}</span>
        <span style="display:block;font-size:11.5px;color:var(--v3-soft);margin-top:6px">{{ s.progress }}% · {{ s.source }}</span>
      </div>
    </div>
    <div class="v3-card"><StepList :steps="road" /></div>
  </div>
</template>
```
Create `frontend/src/views/track/CompetitionPanel.vue`:
```vue
<script setup lang="ts">
import { onMounted, ref } from "vue";
import { loadCompetition } from "../../mock/features";
import SegmentGauge from "../../components/v3/SegmentGauge.vue";
import StepList from "../../components/v3/StepList.vue";
const d = ref<Awaited<ReturnType<typeof loadCompetition>> | null>(null);
onMounted(async () => { d.value = await loadCompetition(); });
const road = [ { name: "报名与组队", det: "完成省赛报名，确认参赛组别", state: "done" as const }, { name: "基础算法刷题", det: "枚举 / 排序 / 搜索 / 动态规划，每日 2 题", state: "cur" as const }, { name: "历年真题模拟", det: "近 5 年省赛真题，限时 4 小时套卷", state: "todo" as const }, { name: "赛前冲刺", det: "错题回看 + 模板整理 + 模拟赛", state: "todo" as const } ];
</script>
<template>
  <div v-if="d" style="display:flex;flex-direction:column;gap:18px">
    <div class="v3-hero">
      <div style="flex:1"><span class="v3-hero__lead">{{ d.days }} 天</span><span class="v3-hero__rest"> 后蓝桥杯省赛</span></div>
      <SegmentGauge :value="d.progress" label="备赛进度" :count="`${d.done} / ${d.total} 任务完成`" />
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
      <div v-for="c in d.competitions" :key="c.name" class="v3-card">
        <span style="display:flex;gap:8px;align-items:center"><span style="flex:1;font-size:13.5px;font-weight:600;color:var(--v3-ink)">{{ c.name }}</span><span class="v3-chip" style="height:20px;font-size:8px">{{ c.level }}</span></span>
        <span style="display:block;font-size:11.5px;color:var(--v3-muted);margin-top:6px">{{ c.meta }}</span>
        <span style="display:block;font-size:11.5px;color:var(--v3-soft);margin-top:6px">匹配度 {{ c.match }}% · {{ c.ddl }}</span>
        <span style="display:block;margin-top:6px;font-size:11px;font-weight:600" :style="{ color: c.joined ? 'var(--v3-ok)' : 'var(--v3-accent)' }">{{ c.joined ? "已加入" : "加入赛道" }}</span>
      </div>
    </div>
    <div class="v3-card"><StepList :steps="road" /></div>
  </div>
</template>
```
Create `frontend/src/views/track/CertPanel.vue`:
```vue
<script setup lang="ts">
import { onMounted, ref } from "vue";
import { Check } from "lucide-vue-next";
import { loadCert } from "../../mock/features";
import SegmentGauge from "../../components/v3/SegmentGauge.vue";
const d = ref<Awaited<ReturnType<typeof loadCert>> | null>(null);
onMounted(async () => { d.value = await loadCert(); });
const heatColor = (l: number) => l === 3 ? "var(--v3-accent)" : l === 2 ? "#2f72c880" : "#2f72c840";
</script>
<template>
  <div v-if="d" style="display:flex;flex-direction:column;gap:18px">
    <div class="v3-hero">
      <div style="flex:1"><span class="v3-hero__lead">{{ d.days }} 天</span><span class="v3-hero__rest"> 后 CET-6 笔试</span></div>
      <SegmentGauge :value="d.progress" label="CET-6 备考" :count="`${d.done} / ${d.total} 天计划`" />
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
      <div v-for="t in d.targets" :key="t.name" class="v3-card">
        <span style="display:flex;gap:8px;align-items:center"><span style="flex:1;font-size:13.5px;font-weight:600;color:var(--v3-ink)">{{ t.name }}</span><span class="v3-chip" style="height:20px;font-size:8px">{{ t.tag }}</span></span>
        <span style="display:block;font-size:11.5px;color:var(--v3-muted);margin-top:6px">{{ t.scope }}</span>
        <span style="display:block;font-size:11.5px;color:var(--v3-soft);margin-top:6px">{{ t.progress > 0 ? t.progress + "%" : "未开始" }} · {{ t.ddl }}</span>
      </div>
    </div>
    <div class="v3-card" style="display:flex;flex-direction:column">
      <div v-for="c in d.checks" :key="c.name" style="display:flex;gap:11px;align-items:center;height:40px;border-bottom:1px solid #ffffff8c">
        <span style="width:18px;height:18px;border-radius:6px;display:flex;align-items:center;justify-content:center" :style="{ background: c.done ? 'var(--v3-ok)' : '#ffffff99' }"><Check v-if="c.done" :size="11" color="#fff" /></span>
        <span style="flex:1;font-size:12px" :style="{ color: c.done ? 'var(--v3-faint)' : 'var(--v3-ink)' }">{{ c.name }}</span>
        <span style="font-size:9.5px;color:var(--v3-faint)">{{ c.meta }}</span>
      </div>
      <div style="display:flex;gap:12px;align-items:center;margin-top:10px">
        <span style="font-size:10.5px;color:var(--v3-muted)">近 7 天</span>
        <span style="display:flex;gap:5px;flex:1"><span v-for="(l, i) in d.heat" :key="i" style="flex:1;height:22px;border-radius:6px" :style="{ background: heatColor(l) }" /></span>
        <span style="font-size:11px;font-weight:700;color:var(--v3-accent)">连续 {{ d.streak }} 天</span>
      </div>
    </div>
  </div>
</template>
```

- [ ] **Step 4: 运行确认通过**

Run: `npm test -- src/views/TrackPage.test.ts`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/views/TrackPage.vue frontend/src/views/track/ frontend/src/views/TrackPage.test.ts
git commit -m "feat(frontend): add growth-track hub with kaoyan/competition/cert tabs"
```

---

### Task 8: ServicesPage（校园办事）

**Files:**
- Create: `frontend/src/views/ServicesPage.vue`
- Test: `frontend/src/views/ServicesPage.test.ts`

**Interfaces:**
- Consumes: `loadServices`、`StepList`、`CiteChip`、`ComputedSuggestionCard`。
- Produces: 默认导出 SFC；提问框 submit → router.push('/assistant?q=...')（按需 LLM 入口）。

- [ ] **Step 1: 写失败测试**

Create `frontend/src/views/ServicesPage.test.ts`:
```ts
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import ServicesPage from "./ServicesPage.vue";

describe("ServicesPage", () => {
  it("renders 8 categories and 4 flow steps", async () => {
    const w = mount(ServicesPage, { global: { stubs: { Teleport: true, RouterLink: true } } });
    await new Promise((r) => setTimeout(r, 0));
    expect(w.findAll(".svc-cat")).toHaveLength(8);
    expect(w.text()).toContain("学院教务审核");
  });
});
```

- [ ] **Step 2: 运行确认失败**

Run: `npm test -- src/views/ServicesPage.test.ts`
Expected: FAIL（module not found）。

- [ ] **Step 3: 实现 ServicesPage**

Create `frontend/src/views/ServicesPage.vue`:
```vue
<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { loadServices } from "../mock/features";
import StepList from "../components/v3/StepList.vue";
import CiteChip from "../components/v3/CiteChip.vue";
const router = useRouter();
const d = ref<Awaited<ReturnType<typeof loadServices>> | null>(null);
const q = ref("");
onMounted(async () => { d.value = await loadServices(); });
function ask() { router.push({ path: "/assistant", query: { q: q.value } }); }
</script>
<template>
  <div v-if="d" style="display:flex;flex-direction:column;gap:18px">
    <div class="v3-card" style="display:flex;flex-direction:column;gap:10px">
      <form style="display:flex;gap:10px;align-items:center" @submit.prevent="ask">
        <input v-model="q" placeholder="描述你要办的事，例如「怎么开在读证明」" style="flex:1;height:42px;border:0;border-radius:12px;background:#ffffffb8;padding:0 14px;font-size:12px;color:var(--v3-ink)" />
        <button class="v3-btn" type="submit">问 AI</button>
      </form>
    </div>
    <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:12px">
      <div v-for="c in d.categories" :key="c.name" class="v3-card svc-cat">
        <span style="display:block;font-size:12px;font-weight:600;color:var(--v3-ink)">{{ c.name }}</span>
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
```

- [ ] **Step 4: 运行确认通过**

Run: `npm test -- src/views/ServicesPage.test.ts`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/views/ServicesPage.vue frontend/src/views/ServicesPage.test.ts
git commit -m "feat(frontend): add campus services page with RAG ask entry and flow guide"
```

---

### Task 9: 全量验证 + 浏览器走查

**Files:** 无新增（验证任务）。

- [ ] **Step 1: 类型检查 + 全测试 + 构建**

Run: `npm run typecheck && npm test && npm run build`
Expected: 三者全绿。

- [ ] **Step 2: 起 dev server 浏览器走查（golden path）**

Run: `npm run dev`（后台）。用浏览器登录 2023001/student123456，依次访问 /graduation、/track（切三 tab）、/services；核对：侧栏 10 项分组、无「错题」、Hero 双色+分段 gauge、表格 8 行、建议卡零 token 文案、办事 8 宫格+4 步；切深色主题无破版；窄屏（<900px）不溢出。
Expected: 与用户 pen frame 观感一致；控制台无错误。

- [ ] **Step 3: 回归既有页**

访问 /today、/schedule、/plans、/library、/assistant 确认 V4 旧页未被 v3.css 破坏（v3 类名前缀隔离）。
Expected: 旧页正常。

- [ ] **Step 4: Commit（如有走查修复）**

```bash
git add -A frontend/src
git commit -m "fix(frontend): polish F1 increment-1 after browser walkthrough"
```

---

## Self-Review（对照 spec）

- §3 IA/路由：Task 4（10 项分组）+ Task 5（graduation/track/services）覆盖；track/compare、library/:docId、admin/knowledge-gaps 属增量2。
- §4 毕业自查/考研/竞赛/考证/校园办事：Task 6/7/8 覆盖。
- §4.1 零 token 契约：Task 1 规则引擎 + Task 3 ComputedSuggestionCard + Task 6/8 使用；OnDemand 入口=问 AI 按钮 router.push('/assistant')。
- §5 mock 约定：Task 2 loader 单点 swap；localStorage key 沿用 store.ts 既有 `campus.frontend-demo.v1`（features 为只读 demo，不写 storage）。
- 类型一致：suggestion/features/primitives 签名在各任务 Interfaces 与代码中一致。
- 无占位符：所有代码步给出实码（含 Competition/Cert panel 完整 SFC、AppShell 分组导航与 Week Card 代码）。