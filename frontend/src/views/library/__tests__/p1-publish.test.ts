import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import ElementPlus from "element-plus";
import type { DocumentVersion, LibraryDocument } from "../../../api/types";

vi.mock("../../../api/client", () => {
  class ApiError extends Error {
    code: string;
    status: number;
    constructor(code = "", message = "", status = 0) {
      super(message);
      this.code = code;
      this.status = status;
    }
  }
  return {
    api: vi.fn(),
    ApiError,
    formatDate: (v: string | null | undefined) => (v ? v.slice(0, 10) : "—"),
  };
});

import { api } from "../../../api/client";
import LibraryGovernPage from "../LibraryGovernPage.vue";
import VersionReviewPage from "../../admin/VersionReviewPage.vue";

const mockedApi = vi.mocked(api);

function makeVersion(overrides: Partial<DocumentVersion> = {}): DocumentVersion {
  return {
    id: 101,
    document_id: 10,
    document_title: "学分修读管理办法",
    version_no: 1,
    status: "published",
    publisher: "教务处",
    source_url: "https://example.edu/rules",
    file_name: "rules-v1.pdf",
    file_type: "pdf",
    published_at: "2025-09-01",
    effective_at: "2025-09-01",
    expires_at: null,
    departments: ["人工智能学院"],
    grades: ["2023级"],
    chunk_count: 6,
    embedding_dimension: 256,
    build_state: "succeeded",
    needs_ocr: false,
    error_message: "",
    withdraw_reason: "",
    is_demo: false,
    created_at: "2025-09-01T08:00:00Z",
    ...overrides,
  };
}

function makeDoc(versions: DocumentVersion[]): LibraryDocument {
  return {
    id: 10,
    title: "学分修读管理办法",
    category: "教务制度",
    scope: "campus",
    status: "active",
    is_demo: false,
    created_at: "2025-09-01T08:00:00Z",
    version_count: versions.length,
    published_count: versions.filter((v) => v.status === "published").length,
    latest_version: versions[0] ?? null,
    versions,
    available_scopes: [],
  };
}

const META = {
  departments: ["人工智能学院", "数学与大数据学院"],
  grades: ["2023级", "2024级"],
  categories: ["教务制度", "综合"],
  accept: [".pdf", ".docx", ".md", ".txt"],
};

async function createTestRouter(initialPath: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/library/govern", component: LibraryGovernPage },
      { path: "/admin/versions/:id", component: VersionReviewPage },
      { path: "/admin/documents/:id", component: { template: "<div />" } },
      { path: "/admin/documents/new", component: { template: "<div />" } },
    ],
  });
  await router.push(initialPath);
  await router.isReady();
  return router;
}

beforeEach(() => {
  mockedApi.mockReset();
});

describe("P1 publish_sends_only_explicit_replacements", () => {
  it("defaults to empty replacement selection in LibraryGovernPage, sends replaces_version_ids + expected_version, and preserves replaced_ids flash after refresh", async () => {
    const v3 = makeVersion({ id: 103, version_no: 3, status: "ready", grades: ["2023级"] });
    const v2 = makeVersion({ id: 102, version_no: 2, status: "published", grades: ["2024级"] });
    const v1 = makeVersion({ id: 101, version_no: 1, status: "published", grades: ["2023级"] });
    let docState = makeDoc([v3, v2, v1]);
    const publishCalls: Array<{ path: string; body: unknown }> = [];

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/admin/meta") return META;
      if (path.startsWith("/admin/documents?")) return { items: [docState], total: 1 };
      if (path === "/admin/documents/10") return docState;
      if (path.endsWith("/preview")) {
        const verId = Number(path.split("/")[3]);
        const ver = docState.versions.find((v) => v.id === verId) ?? v3;
        return { version: ver, chunks: [{ id: 1, chunk_index: 0, heading_path: "第一章", content: "32 学分" }] };
      }
      if (path === "/admin/versions/103/publish" && options?.method === "POST") {
        publishCalls.push({ path, body: options.body });
        const body = options.body as { replaces_version_ids: number[] };
        const replaced = body.replaces_version_ids;
        const publishedV3 = { ...v3, status: "published" as const };
        docState = makeDoc([
          publishedV3,
          v2,
          replaced.includes(101) ? { ...v1, status: "withdrawn" as const } : v1,
        ]);
        return { version: publishedV3, replaced_ids: replaced };
      }
      throw new Error(`unexpected api call: ${options?.method || "GET"} ${path}`);
    });

    // 1. 不勾选任何旧版 -> 必须发 replaces_version_ids: [] + expected_version: 3（不含拼错的 replace_version_ids）
    const routerA = await createTestRouter("/library/govern?section=documents");
    const wA = mount(LibraryGovernPage, { global: { plugins: [routerA, ElementPlus] } });
    await flushPromises();

    const cb101A = wA.find('[data-testid="govern-replace-checkbox-101"]').element as HTMLInputElement;
    const cb102A = wA.find('[data-testid="govern-replace-checkbox-102"]').element as HTMLInputElement;
    expect(cb101A.checked).toBe(false);
    expect(cb102A.checked).toBe(false);

    await wA.find('[data-testid="govern-publish-btn"]').trigger("click");
    await flushPromises();

    expect(publishCalls).toHaveLength(1);
    expect(publishCalls[0].body).toEqual({ replaces_version_ids: [], expected_version: 3 });
    expect("replace_version_ids" in (publishCalls[0].body as Record<string, unknown>)).toBe(false);
    expect(wA.find('[data-testid="govern-flash"]').text()).toContain("已发布");
    expect(wA.find('[data-testid="govern-flash"]').text()).toContain("适用条件");
    wA.unmount();

    // 2. 仅显式勾选 v1（不勾选 2024 级 v2）-> 只传 [101]，刷新后保留 replaced_ids 回显
    docState = makeDoc([v3, v2, v1]);
    publishCalls.length = 0;

    const routerB = await createTestRouter("/library/govern?section=documents");
    const wB = mount(LibraryGovernPage, { global: { plugins: [routerB, ElementPlus] } });
    await flushPromises();

    await wB.find('[data-testid="govern-replace-checkbox-101"]').setValue(true);
    await wB.find('[data-testid="govern-publish-btn"]').trigger("click");
    await flushPromises();

    expect(publishCalls).toHaveLength(1);
    expect(publishCalls[0].body).toEqual({ replaces_version_ids: [101], expected_version: 3 });
    const flashText = wB.find('[data-testid="govern-flash"]').text();
    expect(flashText).toContain("v3 已发布");
    expect(flashText).toContain("同时下架 1 个旧版本");
    expect(flashText).toContain("适用条件");
    wB.unmount();
  });

  it("prefills departments/grades from revised version with blank dates and labels async queued upload as 待构建", async () => {
    const v1 = makeVersion({
      id: 101,
      version_no: 1,
      status: "published",
      departments: ["人工智能学院"],
      grades: ["2023级"],
      effective_at: "2025-09-01",
      expires_at: "2026-09-01",
    });
    const v2Queued = makeVersion({
      id: 104,
      version_no: 2,
      status: "processing",
      build_state: "queued",
      chunk_count: 0,
    });
    let docState = makeDoc([v1]);
    let uploadedForm: FormData | undefined;

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; form?: FormData }) => {
      if (path === "/admin/meta") return META;
      if (path.startsWith("/admin/documents?")) return { items: [docState], total: 1 };
      if (path === "/admin/documents/10") return docState;
      if (path === "/admin/versions/101/preview") return { version: v1, chunks: [] };
      if (path === "/admin/documents/10/versions" && options?.method === "POST") {
        uploadedForm = options.form;
        docState = makeDoc([v2Queued, v1]);
        return { document: docState, version: v2Queued };
      }
      throw new Error(`unexpected api call: ${options?.method || "GET"} ${path}`);
    });

    const router = await createTestRouter("/library/govern?section=documents");
    const wrapper = mount(LibraryGovernPage, { global: { plugins: [router, ElementPlus] } });
    await flushPromises();

    await wrapper.find('[data-testid="govern-append-version-btn"]').trigger("click");
    await flushPromises();

    // 预填待修订版本的院系与年级，日期留空由用户重新核对
    const deptChips = wrapper.findAll('[data-testid="govern-upload-departments"] .tag-chip.is-on');
    const gradeChips = wrapper.findAll('[data-testid="govern-upload-grades"] .tag-chip.is-on');
    expect(deptChips.map((c) => c.text())).toEqual(["人工智能学院"]);
    expect(gradeChips.map((c) => c.text())).toEqual(["2023级"]);
    expect((wrapper.find('[data-testid="govern-upload-effective-at"]').element as HTMLInputElement).value).toBe("");
    expect((wrapper.find('[data-testid="govern-upload-expires-at"]').element as HTMLInputElement).value).toBe("");

    // 上传异步排队版本：标「待构建」，而非「已解析」
    const fileInput = wrapper.find('input[type="file"]');
    const file = new File(["new policy"], "policy-v2.txt", { type: "text/plain" });
    Object.defineProperty(fileInput.element, "files", { value: [file], configurable: true });
    await fileInput.trigger("change");
    await wrapper.find('[data-testid="govern-upload-form"]').trigger("submit");
    await flushPromises();

    expect(uploadedForm?.get("departments")).toBe(JSON.stringify(["人工智能学院"]));
    expect(uploadedForm?.get("grades")).toBe(JSON.stringify(["2023级"]));
    const flash = wrapper.find('[data-testid="govern-flash"]').text();
    expect(flash).toContain("待构建");
    expect(flash).not.toContain("完成解析");
    wrapper.unmount();
  });

  it("defaults to empty replacement selection in VersionReviewPage and sends only explicitly checked IDs", async () => {
    const v3 = makeVersion({ id: 103, version_no: 3, status: "ready", grades: ["2023级"] });
    const v2 = makeVersion({ id: 102, version_no: 2, status: "published", grades: ["2024级"] });
    const v1 = makeVersion({ id: 101, version_no: 1, status: "published", grades: ["2023级"] });
    let docState = makeDoc([v3, v2, v1]);
    const publishBodies: unknown[] = [];

    mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
      if (path === "/admin/meta") return META;
      if (path === "/admin/versions/103/preview") {
        return { version: docState.versions.find((v) => v.id === 103) ?? v3, chunks: [] };
      }
      if (path === "/admin/documents/10") return docState;
      if (path === "/admin/versions/103/publish" && options?.method === "POST") {
        publishBodies.push(options.body);
        const publishedV3 = { ...v3, status: "published" as const };
        docState = makeDoc([publishedV3, v2, { ...v1, status: "withdrawn" as const }]);
        return { version: publishedV3, replaced_ids: [101] };
      }
      throw new Error(`unexpected api call: ${options?.method || "GET"} ${path}`);
    });

    const router = await createTestRouter("/admin/versions/103");
    const wrapper = mount(VersionReviewPage, { global: { plugins: [router, ElementPlus] } });
    await flushPromises();

    expect((wrapper.find('[data-testid="review-replace-checkbox-101"]').element as HTMLInputElement).checked).toBe(false);
    expect((wrapper.find('[data-testid="review-replace-checkbox-102"]').element as HTMLInputElement).checked).toBe(false);

    await wrapper.find('[data-testid="review-replace-checkbox-101"]').setValue(true);
    await wrapper.find('[data-testid="review-publish-btn"]').trigger("click");
    await flushPromises();

    expect(publishBodies).toEqual([{ replaces_version_ids: [101], expected_version: 3 }]);
    const flash = wrapper.find('[data-testid="review-flash"]').text();
    expect(flash).toContain("已发布 v3");
    expect(flash).toContain("适用条件");
    expect(flash).toContain("同时下架 1 个旧版本");
    wrapper.unmount();
  });
});
