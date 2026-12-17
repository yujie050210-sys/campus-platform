import { defineComponent, h } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { RouterView } from "vue-router";

vi.mock("../../api/client", () => {
  class ApiError extends Error {
    code: string;
    status: number;
    requestId: string;
    detail: Record<string, unknown>;
    constructor(
      code: string,
      message: string,
      status = 400,
      requestId = "",
      detail: Record<string, unknown> = {},
    ) {
      super(message);
      this.code = code;
      this.status = status;
      this.requestId = requestId;
      this.detail = detail;
    }
  }
  return {
    api: vi.fn(),
    ApiError,
    setCsrf: vi.fn(),
    onUnauthorized: vi.fn(),
    newIdempotencyKey: () => "rule-key-1",
    formatDate: (v: string | null | undefined) => (v ? v.slice(0, 10) : "—"),
    formatDateTime: (v: string | null | undefined) => (v ? v.slice(0, 16) : "—"),
    formatMinutes: (s: number) => `${Math.round(s / 60)} 分钟`,
  };
});

import { api, ApiError } from "../../api/client";
import type { LibraryDocument, RuleSaveResponse } from "../../api/types";
import { router } from "../../router";
import { useAuth } from "../../stores/auth";
import AcademicRulesPage from "./AcademicRulesPage.vue";

const mockedApi = vi.mocked(api);

const mountedWrappers: ReturnType<typeof mount>[] = [];

function track<T extends ReturnType<typeof mount>>(wrapper: T): T {
  mountedWrappers.push(wrapper);
  return wrapper;
}

function makeVersion(overrides: Record<string, unknown> = {}) {
  return {
    id: 101,
    document_id: 10,
    document_title: "本科培养方案汇编",
    version_no: 2,
    status: "published",
    publisher: "教务处",
    source_url: "",
    file_name: "plan.pdf",
    file_type: "pdf",
    published_at: "2026-09-01",
    effective_at: "2026-09-01",
    expires_at: null,
    departments: ["人工智能学院"],
    grades: ["2023级"],
    chunk_count: 12,
    embedding_dimension: 64,
    build_state: "ready",
    needs_ocr: false,
    error_message: "",
    withdraw_reason: "",
    is_demo: false,
    created_at: "2026-09-01T00:00:00Z",
    ...overrides,
  };
}

function makeDocuments(): { items: LibraryDocument[]; total: number; page: number; page_size: number } {
  return {
    items: [
      {
        id: 10,
        title: "本科培养方案汇编",
        category: "培养方案",
        scope: "campus",
        status: "active",
        is_demo: false,
        created_at: "2026-09-01T00:00:00Z",
        version_count: 2,
        published_count: 1,
        latest_version: null,
        versions: [],
        available_scopes: [],
      },
    ],
    total: 1,
    page: 1,
    page_size: 100,
  };
}

function setupDefaultApi(saveHandler?: (body: unknown) => RuleSaveResponse) {
  mockedApi.mockImplementation(async (path: string, options?: { method?: string; body?: unknown }) => {
    if (path === "/admin/meta") {
      return {
        departments: ["人工智能学院", "数学与大数据学院"],
        grades: ["2023级", "2024级"],
      };
    }
    if (path === "/admin/documents?page_size=100") {
      return makeDocuments();
    }
    if (path === "/admin/documents/10") {
      return {
        ...makeDocuments().items[0],
        versions: [
          makeVersion({ id: 100, version_no: 1, status: "withdrawn" }),
          makeVersion({ id: 101, version_no: 2, status: "published", document_title: "本科培养方案汇编" }),
          makeVersion({ id: 102, version_no: 3, status: "ready" }),
        ],
      };
    }
    if (path === "/admin/academics/rules" && options?.method === "PUT") {
      if (saveHandler) return saveHandler(options.body);
      return {
        id: 1,
        department: "人工智能学院",
        grade: "2023级",
        kind: "graduation",
        version_no: 1,
        status: "published",
        source_ref: {
          source_kind: "knowledge_version",
          source_id: 101,
          label: "本科培养方案汇编 v2",
          scope: "campus",
          publisher: "教务处",
          source_url: null,
          file_name: "plan.pdf",
          file_sha256: "abcdef1234567890",
          captured_at: "2026-09-01T00:00:00Z",
          effective_at: "2026-09-01",
          expires_at: null,
          usable: true,
          availability_status: "usable",
          block_reason: null,
        },
        updated_at: "2026-11-20T06:00:00Z",
      };
    }
    throw new Error(`unexpected api call: ${path}`);
  });
}

beforeEach(() => {
  mockedApi.mockReset();
});

afterEach(() => {
  while (mountedWrappers.length > 0) {
    mountedWrappers.pop()?.unmount();
  }
});

describe("AcademicRulesPage", () => {
  it("loads /admin/meta (never /library/meta), disables save when fields or source missing, on 0 rows, or on negative threshold", async () => {
    setupDefaultApi();
    const wrapper = track(mount(AcademicRulesPage));
    await flushPromises();

    const paths = mockedApi.mock.calls.map(([p]) => p);
    expect(paths).toContain("/admin/meta");
    expect(paths).not.toContain("/library/meta");

    const saveBtn = wrapper.find('[data-testid="save-rule-btn"]');
    expect((saveBtn.element as HTMLButtonElement).disabled).toBe(true);
    expect(wrapper.find('[data-testid="source-hint"]').text()).toContain("请先绑定来源文档版本");

    // 填全顶部与第一行，但未绑定来源版本时仍禁用
    await wrapper.find('[data-testid="rule-department"]').setValue("人工智能学院");
    await wrapper.find('[data-testid="rule-grade"]').setValue("2023级");
    await wrapper.find('[data-testid="rule-kind"]').setValue("graduation");
    await wrapper.find('[data-testid="req-title"]').setValue("通识必修学分");
    await wrapper.find('[data-testid="req-courses"]').setValue("高等数学,大学英语");
    await wrapper.find('[data-testid="req-min-credit"]').setValue("12");
    expect((saveBtn.element as HTMLButtonElement).disabled).toBe(true);
    expect(wrapper.find('[data-testid="source-hint"]').exists()).toBe(true);

    // 绑定文档后只保留 published 版本；选中版本后启用保存
    await wrapper.find('[data-testid="rule-document"]').setValue("10");
    await flushPromises();
    const versionOptions = wrapper.findAll('[data-testid="rule-version"] option');
    expect(versionOptions).toHaveLength(2);
    expect(versionOptions[1].text()).toContain("v2 · 本科培养方案汇编");
    await wrapper.find('[data-testid="rule-version"]').setValue("101");
    expect((saveBtn.element as HTMLButtonElement).disabled).toBe(false);

    // 负阈值禁用保存并行内报错
    await wrapper.find('[data-testid="req-min-credit"]').setValue("-1");
    expect((saveBtn.element as HTMLButtonElement).disabled).toBe(true);
    expect(wrapper.find('[data-testid="req-row-error"]').exists()).toBe(true);

    // 删除至 0 行要求项时禁用保存
    await wrapper.find('[data-testid="req-remove"]').trigger("click");
    expect(wrapper.findAll('[data-testid="req-row"]')).toHaveLength(0);
    expect(wrapper.find('[data-testid="req-empty-hint"]').text()).toContain("至少需要 1 条要求项");
    expect((saveBtn.element as HTMLButtonElement).disabled).toBe(true);
  });

  it("supports adding/removing rows and submits exact 8 keys with pass_score=null, then keeps save banner visible", async () => {
    const capturedPayloads: unknown[] = [];
    setupDefaultApi((body) => {
      capturedPayloads.push(body);
      return {
        id: 5,
        department: "人工智能学院",
        grade: "2023级",
        kind: "degree",
        version_no: 2,
        status: "published",
        source_ref: {
          source_kind: "knowledge_version",
          source_id: 101,
          label: "本科培养方案汇编 v2",
          scope: "campus",
          publisher: "教务处",
          source_url: null,
          file_name: "plan.pdf",
          file_sha256: "abcdef1234567890",
          captured_at: "2026-09-01T00:00:00Z",
          effective_at: "2026-09-01",
          expires_at: null,
          usable: true,
          availability_status: "usable",
          block_reason: null,
        },
        updated_at: "2026-11-20T06:00:00Z",
      };
    });

    const wrapper = track(mount(AcademicRulesPage));
    await flushPromises();

    await wrapper.find('[data-testid="rule-department"]').setValue("人工智能学院");
    await wrapper.find('[data-testid="rule-grade"]').setValue("2023级");
    await wrapper.find('[data-testid="rule-kind"]').setValue("degree");
    await wrapper.find('[data-testid="rule-document"]').setValue("10");
    await flushPromises();
    await wrapper.find('[data-testid="rule-version"]').setValue("101");

    // 新增两行再删除中间一行，验证增删生效
    await wrapper.find('[data-testid="req-add"]').trigger("click");
    await wrapper.find('[data-testid="req-add"]').trigger("click");
    expect(wrapper.findAll('[data-testid="req-row"]')).toHaveLength(3);
    await wrapper.findAll('[data-testid="req-remove"]')[1].trigger("click");
    expect(wrapper.findAll('[data-testid="req-row"]')).toHaveLength(2);

    const titles = wrapper.findAll('[data-testid="req-title"]');
    const kinds = wrapper.findAll('[data-testid="req-kind"]');
    const courses = wrapper.findAll('[data-testid="req-courses"]');
    const alternatives = wrapper.findAll('[data-testid="req-alternatives"]');

    await titles[0].setValue("专业核心学分");
    await courses[0].setValue("数据结构， 算法分析, ");
    await alternatives[0].setValue("数据结构进阶");
    await wrapper.find('[data-testid="req-min-credit"]').setValue("8");

    await kinds[1].setValue("gpa_avg");
    await titles[1].setValue("学位课平均绩点");
    await courses[1].setValue("高等数学");
    await wrapper.find('[data-testid="req-min-gpa"]').setValue("2.5");

    const saveBtn = wrapper.find('[data-testid="save-rule-btn"]');
    expect((saveBtn.element as HTMLButtonElement).disabled).toBe(false);
    await saveBtn.trigger("click");
    await flushPromises();

    expect(capturedPayloads).toHaveLength(1);
    const body = capturedPayloads[0] as {
      department: string;
      grade: string;
      kind: string;
      source_version_id: number;
      rule_json: { requirements: Record<string, unknown>[] };
    };
    expect(body.department).toBe("人工智能学院");
    expect(body.grade).toBe("2023级");
    expect(body.kind).toBe("degree");
    expect(body.source_version_id).toBe(101);
    expect(body.rule_json.requirements).toHaveLength(2);
    for (const req of body.rule_json.requirements) {
      expect(Object.keys(req).sort()).toEqual([
        "alternatives",
        "courses",
        "id",
        "kind",
        "min_credit",
        "min_gpa",
        "pass_score",
        "title",
      ]);
      expect(req.pass_score).toBeNull();
    }
    expect(body.rule_json.requirements[0]).toEqual({
      id: "req-1",
      title: "专业核心学分",
      kind: "credit_sum",
      courses: ["数据结构", "算法分析"],
      alternatives: ["数据结构进阶"],
      min_credit: 8,
      min_gpa: null,
      pass_score: null,
    });
    expect(body.rule_json.requirements[1]).toEqual({
      id: "req-2",
      title: "学位课平均绩点",
      kind: "gpa_avg",
      courses: ["高等数学"],
      alternatives: [],
      min_credit: null,
      min_gpa: 2.5,
      pass_score: null,
    });

    const banner = wrapper.find('[data-testid="save-success"]');
    expect(banner.exists()).toBe(true);
    expect(banner.text()).toContain("已保存：v2 · 来源 本科培养方案汇编 v2");
  });

  it("displays RULE_SOURCE_UNUSABLE code, message, and dedicated hint on save rejection", async () => {
    setupDefaultApi(() => {
      throw new ApiError("RULE_SOURCE_UNUSABLE", "规则必须绑定可用的校园来源", 422);
    });

    const wrapper = track(mount(AcademicRulesPage));
    await flushPromises();

    await wrapper.find('[data-testid="rule-department"]').setValue("人工智能学院");
    await wrapper.find('[data-testid="rule-grade"]').setValue("2023级");
    await wrapper.find('[data-testid="rule-kind"]').setValue("graduation");
    await wrapper.find('[data-testid="rule-document"]').setValue("10");
    await flushPromises();
    await wrapper.find('[data-testid="rule-version"]').setValue("101");
    await wrapper.find('[data-testid="req-title"]').setValue("必修课学分");
    await wrapper.find('[data-testid="req-courses"]').setValue("高等数学");
    await wrapper.find('[data-testid="req-min-credit"]').setValue("4");

    await wrapper.find('[data-testid="save-rule-btn"]').trigger("click");
    await flushPromises();

    const errBox = wrapper.find('[data-testid="save-error"]');
    expect(errBox.exists()).toBe(true);
    expect(errBox.text()).toContain("RULE_SOURCE_UNUSABLE");
    expect(errBox.text()).toContain("规则必须绑定可用的校园来源");
    expect(errBox.text()).toContain("来源不可用：需为已发布的校园文档版本");
  });

  it("registers /admin/academic-rules without role exclusivity and exposes nav + section title in AppShell", async () => {
    const resolved = router.resolve("/admin/academic-rules");
    expect(resolved.name).toBe("admin-academic-rules");
    expect(resolved.meta.role).toBeUndefined();

    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuth(pinia);
    auth.ready = true;
    auth.user = {
      id: 1,
      username: "local-owner",
      role: "student",
      display_name: "本地所有者",
      department: "人工智能学院",
      grade: "2023级",
    };

    await router.push("/admin/academic-rules");
    await router.isReady();
    expect(router.currentRoute.value.path).toBe("/library/govern");
    expect(router.currentRoute.value.query.section).toBe("rules");

    const RouterHost = defineComponent({
      name: "TestRouterHost",
      render: () => h(RouterView),
    });

    const shell = track(
      mount(RouterHost, {
        global: {
          plugins: [pinia, router],
          stubs: {
            CommandPalette: true,
            FocusBar: true,
            NotificationBell: true,
            NotificationDrawer: true,
            SyncConflictDrawer: true,
            TasksPage: true,
            AcademicRulesPage: true,
            AdminMessagesPage: true,
          },
        },
      }),
    );
    await flushPromises();

    const libraryNav = shell.find('[data-testid="rail-nav-library"]');
    expect(libraryNav.exists()).toBe(true);
    expect(libraryNav.classes()).toContain("is-active");
    expect(shell.find('[data-testid="workspace-subnav"]').text()).toContain("治理");
    expect(shell.findAll("h1[data-page-title]")).toHaveLength(1);
    expect(shell.find("h1[data-page-title]").text()).toBe("知识库 · 治理");
  });
});
