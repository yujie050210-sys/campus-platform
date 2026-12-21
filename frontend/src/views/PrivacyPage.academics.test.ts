/**
 * B08-F v4 (c7): PrivacyPage 学业清理跨层回归。
 *
 * 使用真实 Vue 组件（PrivacyPage.vue + ImportDialog.vue）+ 真实 Pinia + 真实 VueRouter +
 * 真实 api/client.ts & api/academics.ts + 契约等价的有状态 HTTP 后端模拟（对齐 B1 §3 / B2 §4-5）：
 * - 第四范围 academics 复选框默认选中，清理请求体显式携带所选 scopes
 * - 页面结果回显四范围删除数
 * - 导入并提交成绩 + 保留 pending batch -> PrivacyPage 选中 academics 清理 -> 导出与下载均无学业残留、
 *   暂存/批次清零、删前 pending batch_id 提交返回 404 BATCH_NOT_FOUND 并回 idle
 * - 不勾 academics 时学业事实、批次、暂存、导出及 pending 批次提交均不受影响
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";

import ImportDialog from "../components/academics/ImportDialog.vue";
import PrivacyPage from "./PrivacyPage.vue";
import { api, setCsrf } from "../api/client";
import { useAuth } from "../stores/auth";

const TERM = "2026-2027-1";

interface SimulatedBatch {
  id: number;
  status: "previewed" | "committed";
  kind: "schedule" | "grades";
  term: string;
  scope: "partial" | "full";
  preview_hash: string;
  base_revision: number;
  records: Record<string, unknown>[];
}

interface RecordedRequest {
  method: string;
  path: string;
  body: Record<string, unknown> | null;
  status: number;
}

class StatefulPrivacyAcademicsBackend {
  nextBatchId = 100;
  revision = 0;
  generation = 1;
  batches = new Map<number, SimulatedBatch>();
  courseMeetings: Record<string, unknown>[] = [];
  gradeAttempts: Record<string, unknown>[] = [];
  requests: RecordedRequest[] = [];

  recordCount(): number {
    let total = 0;
    for (const batch of this.batches.values()) {
      total += batch.records.length;
    }
    return total;
  }

  handle(rawUrl: string, init: RequestInit = {}): Response {
    const path = rawUrl.replace(/^https?:\/\/[^/]+/, "");
    const method = (init.method || "GET").toUpperCase();
    const rawBody = typeof init.body === "string" ? init.body : null;
    const body = rawBody ? (JSON.parse(rawBody) as Record<string, unknown>) : null;

    const respond = (status: number, payload: unknown): Response => {
      this.requests.push({ method, path, body, status });
      return new Response(JSON.stringify(payload), {
        status,
        headers: { "Content-Type": "application/json" },
      });
    };

    if (method === "GET" && path === "/api/v1/system/bootstrap") {
      return respond(200, {
        auth_mode: "local",
        workspace_id: "ws-privacy-test",
        generation: this.generation,
        owner_id: 1,
        is_demo: false,
        profile: {
          display_name: "合成学生",
          department: "计算机学院",
          grade: "2023级",
          major: "",
          graduation_year: null,
          school_id: 3442,
          school_name: "重庆文理学院",
        },
        capabilities: {
          study: true,
          govern: true,
          sync: false,
          demo_reset: false,
          desktop_gateway: false,
        },
        generation_model: { provider: "mock", model: "mock-extractive-v1" },
        embedding_model: { provider: "hash", model: "mock-hash-bigram-v1", dimension: 256 },
        csrf_token: "csrf-synthetic-token",
        expires_at: "2026-12-16T04:00:00Z",
      });
    }

    if (method === "POST" && path === "/api/v1/academics/imports") {
      const batchId = ++this.nextBatchId;
      const kind = (body?.kind as "schedule" | "grades") ?? "grades";
      const term = String(body?.term ?? TERM);
      const scope = (body?.scope as "partial" | "full") ?? "partial";
      const records = Array.isArray(body?.records) ? (body.records as Record<string, unknown>[]) : [];
      const normalized = records.map((r) =>
        kind === "grades"
          ? {
              course_name: r.course_name,
              course_kind: r.course_kind ?? "必修",
              credit: typeof r.credit === "string" ? Number(r.credit) : (r.credit ?? 0),
              score_raw: String(r.score_raw ?? "90"),
              score_numeric: r.score_raw === "-0" ? 0 : 90,
              gpa: typeof r.gpa === "string" ? Number(r.gpa) : (r.gpa ?? 3.7),
              attempt_key: r.attempt_key ?? "default",
              term,
            }
          : {
              course_name: r.course_name,
              teacher: r.teacher ?? "合成教师",
              location: r.location ?? "教A-101",
              weekday: r.weekday ?? 1,
              section_start: r.section_start ?? 1,
              section_end: r.section_end ?? 2,
              weeks: r.weeks ?? [1, 2],
              term,
            },
      );
      const batch: SimulatedBatch = {
        id: batchId,
        status: "previewed",
        kind,
        term,
        scope,
        preview_hash: `hash-${batchId}`.padEnd(64, "a"),
        base_revision: this.revision,
        records: normalized,
      };
      this.batches.set(batchId, batch);
      return respond(200, {
        batch_id: batch.id,
        status: batch.status,
        preview_hash: batch.preview_hash,
        kind: batch.kind,
        term: batch.term,
        scope: batch.scope,
        identity_status: "user_attested",
        adapter_version: "p1-v1",
        base_revision: batch.base_revision,
        record_count: normalized.length,
        records: normalized,
        warnings: [],
        expires_at: new Date(Date.now() + 1800_000).toISOString(),
      });
    }

    const commitMatch = /^\/api\/v1\/academics\/imports\/(\d+)\/commit$/.exec(path);
    if (method === "POST" && commitMatch) {
      const batchId = Number(commitMatch[1]);
      const batch = this.batches.get(batchId);
      if (!batch) {
        return respond(404, {
          code: "BATCH_NOT_FOUND",
          message: "批次不存在或已清理",
          request_id: `req-404-${batchId}`,
          detail: {},
        });
      }
      if (batch.status === "committed") {
        return respond(409, {
          code: "BATCH_ALREADY_COMMITTED",
          message: "批次已提交",
          request_id: `req-409-${batchId}`,
          detail: {},
        });
      }
      batch.status = "committed";
      this.revision += 1;
      if (batch.kind === "grades") {
        this.gradeAttempts.push(...batch.records);
      } else {
        this.courseMeetings.push(...batch.records);
      }
      return respond(200, {
        committed: true,
        record_count: batch.records.length,
        revision: this.revision,
      });
    }

    if (method === "GET" && path === "/api/v1/privacy/export") {
      return respond(200, {
        exported_at: "2026-11-18T12:00:00Z",
        profile: {
          username: "synthetic-student",
          display_name: "合成学生",
          department: "计算机学院",
          grade: "2023",
          role: "student",
        },
        plans: [],
        tasks: [],
        focus_sessions: [],
        checkins: [],
        personal_documents: [],
        conversations: [],
        messages: [],
        course_meetings: [...this.courseMeetings],
        grade_attempts: [...this.gradeAttempts],
      });
    }

    if (method === "POST" && path === "/api/v1/privacy/delete-request") {
      if ("password" in (body || {}) || "delete_account" in (body || {})) {
        return respond(422, {
          code: "VALIDATION_ERROR",
          message: "不允许传入 password 或 delete_account",
          request_id: "req-extra-field",
          detail: {},
        });
      }
      if (body?.confirm !== true) {
        return respond(422, {
          code: "CONFIRM_REQUIRED",
          message: "必须显式确认清理",
          request_id: "req-confirm",
          detail: {},
        });
      }
      const scopes = Array.isArray(body?.scopes) ? (body.scopes as string[]) : [];
      const removed: Record<string, number> = {};
      if (scopes.includes("personal_documents")) removed.personal_documents = 0;
      if (scopes.includes("conversations")) removed.conversations = 0;
      if (scopes.includes("study")) removed.study = 0;
      if (scopes.includes("academics")) {
        removed.course_meetings = this.courseMeetings.length;
        removed.grade_attempts = this.gradeAttempts.length;
        removed.academic_import_batches = this.batches.size;
        removed.academic_import_records = this.recordCount();
        this.courseMeetings = [];
        this.gradeAttempts = [];
        this.batches.clear();
      }
      this.generation += 1;
      return respond(200, {
        ok: true,
        scopes: [...scopes].sort(),
        removed,
        failed_files: 0,
        generation: this.generation,
        note: "已保留本机所有者绑定；软删及历史备份副本不被物理擦除。",
      });
    }

    throw new Error(`Unexpected endpoint: ${method} ${path}`);
  }
}

const mountedWrappers: ReturnType<typeof mount>[] = [];
let backend: StatefulPrivacyAcademicsBackend;

async function settle() {
  await flushPromises();
  await nextTick();
  await flushPromises();
}

async function mountPrivacyPage() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuth(pinia);
  await auth.bootstrap();

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", component: PrivacyPage },
    ],
  });
  await router.push("/");
  await router.isReady();

  const wrapper = mount(PrivacyPage, {
    attachTo: document.body,
    global: { plugins: [pinia, router] },
  });
  mountedWrappers.push(wrapper);
  await settle();
  return wrapper;
}

async function previewViaDialog(kind: "schedule" | "grades", courseName: string) {
  const dialog = mount(ImportDialog, {
    attachTo: document.body,
    props: { modelValue: true },
    global: { plugins: [createPinia()], stubs: { Teleport: true } },
  });
  mountedWrappers.push(dialog);
  await settle();

  await dialog.findAll("select")[0].setValue(kind);
  await dialog.find('input[type="text"]').setValue(TERM);
  await dialog.findAll('[role="tab"]')[1].trigger("click");

  const row =
    kind === "grades"
      ? {
          course_name: courseName,
          course_kind: "学科基础",
          credit: "3.00",
          score_raw: "92",
          gpa: "4.00",
          attempt_key: "default",
          term: TERM,
        }
      : {
          course_name: courseName,
          teacher: "合成教师",
          location: "教A-101",
          weekday: 1,
          section_start: 1,
          section_end: 2,
          weeks: [1, 2],
          term: TERM,
        };

  await dialog.find("textarea").setValue(JSON.stringify([row]));
  await dialog.findAll(".dialog-footer button").find((b) => b.text().includes("生成预览"))!.trigger("click");
  await settle();
  expect(dialog.find(".import-dialog").attributes("data-phase")).toBe("previewed");
  return dialog;
}

async function commitViaDialog(dialog: ReturnType<typeof mount>, expectedPhase: "committed" | "idle" = "committed") {
  await dialog.findAll(".dialog-footer button").find((b) => b.text().includes("提交导入"))!.trigger("click");
  await settle();
  await dialog.findAll(".confirm-actions button").find((b) => b.text().includes("确认提交"))!.trigger("click");
  await settle();
  expect(dialog.find(".import-dialog").attributes("data-phase")).toBe(expectedPhase);
}

beforeEach(() => {
  backend = new StatefulPrivacyAcademicsBackend();
  setCsrf("csrf-synthetic-token");
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => backend.handle(String(input), init));
});

afterEach(() => {
  while (mountedWrappers.length > 0) {
    mountedWrappers.pop()?.unmount();
  }
  vi.unstubAllGlobals();
  setCsrf("");
});

describe("PrivacyPage v4 academics end-to-end privacy loop", () => {
  it("renders fourth 'academics' checkbox unchecked by default alongside existing three scopes and updated copy", async () => {
    const page = await mountPrivacyPage();
    const scopeChecks = page.findAll('.scope-list input[type="checkbox"]');
    expect(scopeChecks).toHaveLength(4);
    expect(scopeChecks.map((el) => el.attributes("value"))).toEqual([
      "personal_documents",
      "conversations",
      "study",
      "academics",
    ]);
    for (const check of scopeChecks) {
      expect((check.element as HTMLInputElement).checked).toBe(false);
    }
    expect(page.find('input[type="password"]').exists()).toBe(false);
    expect(page.text()).toContain("学业与课表数据");
    expect(page.text()).toContain("课表与成绩事实记录");
    expect(page.text()).toContain("个人 Wiki");
    expect(page.text()).toContain("个人模型配置");
    expect(page.text()).toContain("历史兼容目标");
  });

  it("never submits without review and clears confirmation when the selection changes or is canceled", async () => {
    const page = await mountPrivacyPage();
    expect(page.find("button.btn-danger").attributes("disabled")).toBeDefined();
    await page.find("input[value=study]").setValue(true);
    await page.findAll('input[type="checkbox"]')[4].setValue(true);
    await page.find("button.btn-danger").trigger("click");
    expect(page.find(".confirmation").text()).toContain("学习与打卡记录");
    await page.find(".confirmation button.btn-secondary").trigger("click");
    expect(page.find(".confirmation").exists()).toBe(false);
    await page.findAll('input[type="checkbox"]')[4].setValue(true);
    await page.find("button.btn-danger").trigger("click");
    await page.find("input[value=academics]").setValue(true);
    expect(page.find(".confirmation").exists()).toBe(false);
    expect(page.find("button.btn-danger").attributes("disabled")).toBeDefined();
    expect(backend.requests.some(r => r.path.includes("delete-request"))).toBe(false);
  });

  it("discards a pending confirmation if the workspace generation changes", async () => {
    const page = await mountPrivacyPage();
    await page.find("input[value=study]").setValue(true);
    await page.findAll('input[type="checkbox"]')[4].setValue(true);
    await page.find("button.btn-danger").trigger("click");
    useAuth().generation++;
    await page.find(".confirmation button.btn-danger").trigger("click");
    await settle();
    expect(page.find(".confirmation").exists()).toBe(false);
    expect(backend.requests.some(r => r.path.includes("delete-request"))).toBe(false);
  });

  it("leaves academic facts, batches, payloads, export, and pending batches intact when 'academics' is unchecked", async () => {
    const committedDialog = await previewViaDialog("grades", "离散数学-隔离保留");
    await commitViaDialog(committedDialog, "committed");
    const pendingDialog = await previewViaDialog("schedule", "计算机网络-待提交保留");

    const page = await mountPrivacyPage();
    const academicsCheck = page.find('input[type="checkbox"][value="academics"]');
    for (const input of page.findAll(".scope-list input").slice(0, 3)) await input.setValue(true);
    expect((academicsCheck.element as HTMLInputElement).checked).toBe(false);

    await page.findAll('input[type="checkbox"]')[4].setValue(true);

    await page.find("button.btn-danger").trigger("click");
    const beforeReqCount = backend.requests.length;
    await page.findAll("button").find((b) => b.text().includes("执行清理"))!.trigger("click");
    await settle();

    const delReq = backend.requests.slice(beforeReqCount).find((r) => r.path === "/api/v1/privacy/delete-request");
    expect(delReq).toBeDefined();
    expect(delReq!.status).toBe(200);
    expect(delReq!.body).toEqual({
      confirm: true,
      scopes: ["personal_documents", "conversations", "study"],
    });

    // 页面回显三范围计数与 academics 本次未选择
    const resultText = page.find(".delete-result").text();
    expect(resultText).toContain("个人资料与 Wiki");
    expect(resultText).toContain("问答会话与模型配置");
    expect(resultText).toContain("学习计划、任务、专注与打卡");
    expect(resultText).toContain("学业数据");
    expect(resultText).toContain("本次未选择（未清理）");

    // 学业事实、批次与暂存行均完整保留
    expect(backend.gradeAttempts).toHaveLength(1);
    expect(backend.batches.size).toBe(2);
    expect(backend.recordCount()).toBe(2);

    const exported = await api<{ grade_attempts: { course_name: string }[] }>("/privacy/export");
    expect(exported.grade_attempts.map((g) => g.course_name)).toEqual(["离散数学-隔离保留"]);

    // 保留的 pending 批次仍可正常提交
    await commitViaDialog(pendingDialog, "committed");
    expect(backend.courseMeetings).toHaveLength(1);
  });

  it("cross-layer regression: imports/commits grades + keeps pending batch, cleans all 4 scopes via PrivacyPage, empties export/batches/records, and gets 404 on stale commit", async () => {
    // 1. 导入并提交成绩 + 保留第二个待提交课表批次
    const committedDialog = await previewViaDialog("grades", "高等代数-闭环清理");
    await commitViaDialog(committedDialog, "committed");
    const pendingDialog = await previewViaDialog("schedule", "操作系统-待提交失效");

    expect(backend.gradeAttempts).toHaveLength(1);
    expect(backend.batches.size).toBe(2);
    expect(backend.recordCount()).toBe(2);

    const beforeExport = await api<{ grade_attempts: { course_name: string }[] }>("/privacy/export");
    expect(beforeExport.grade_attempts.map((g) => g.course_name)).toEqual(["高等代数-闭环清理"]);

    // 2. 通过真实 PrivacyPage 主动全选（含 academics）执行清理（无口令）
    const page = await mountPrivacyPage();
    for (const input of page.findAll(".scope-list input")) await input.setValue(true);
    await page.findAll('input[type="checkbox"]')[4].setValue(true);

    await page.find("button.btn-danger").trigger("click");
    const beforeReqCount = backend.requests.length;
    await page.findAll("button").find((b) => b.text().includes("执行清理"))!.trigger("click");
    await settle();

    const delReq = backend.requests.slice(beforeReqCount).find((r) => r.path === "/api/v1/privacy/delete-request");
    expect(delReq).toBeDefined();
    expect(delReq!.status).toBe(200);
    expect(delReq!.body).toEqual({
      confirm: true,
      scopes: ["personal_documents", "conversations", "study", "academics"],
    });

    // 3. 结果回显展示四个范围的删除数
    const summaryText = page.find(".delete-result").text();
    expect(summaryText).toContain("已清理 0 项");
    expect(summaryText).toContain("已清理 0 个会话");
    expect(summaryText).toContain("已清理 0 条");
    expect(summaryText).toContain("课表 0 条、成绩 1 条、导入批次 2 个、暂存记录 2 条");

    // 4. 暂存与批次清零、导出无残留（含页面「下载 JSON」真实导出路径）
    expect(backend.gradeAttempts).toHaveLength(0);
    expect(backend.courseMeetings).toHaveLength(0);
    expect(backend.batches.size).toBe(0);
    expect(backend.recordCount()).toBe(0);

    const afterExport = await api<{ course_meetings: unknown[]; grade_attempts: unknown[] }>("/privacy/export");
    expect(afterExport.course_meetings).toEqual([]);
    expect(afterExport.grade_attempts).toEqual([]);

    let exportedBlob: Blob | null = null;
    const createUrlSpy = vi.spyOn(URL, "createObjectURL").mockImplementation((obj: Blob | MediaSource) => {
      exportedBlob = obj as Blob;
      return "blob:mock-export";
    });
    const revokeUrlSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const anchorClickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      await page.findAll("button").find((b) => b.text().includes("下载 JSON"))!.trigger("click");
      await settle();
      expect(exportedBlob).not.toBeNull();
      const downloaded = JSON.parse(await exportedBlob!.text()) as {
        course_meetings: unknown[];
        grade_attempts: unknown[];
      };
      expect(downloaded.course_meetings).toEqual([]);
      expect(downloaded.grade_attempts).toEqual([]);
    } finally {
      createUrlSpy.mockRestore();
      revokeUrlSpy.mockRestore();
      anchorClickSpy.mockRestore();
    }

    // 5. 对清理前创建的 pending batch_id 再次通过 ImportDialog 提交：404 BATCH_NOT_FOUND 并回 idle
    await commitViaDialog(pendingDialog, "idle");
    expect(pendingDialog.text()).toContain("BATCH_NOT_FOUND");
  });
});
