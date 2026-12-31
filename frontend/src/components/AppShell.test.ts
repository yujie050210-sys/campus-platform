/**
 * F02-03 §3.6 / O-001：壳层按需面板的引用深链。
 * 引用编号保持字符串（会话引用 `s-{turn_id}-{citation_no}`），项目路由上带 project_id，legacy 路由不带。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter, type Router } from "vue-router";
import { createPinia, setActivePinia } from "pinia";

/** 壳层只用到的工作区身份字段；user 存在时才会渲染工作区视图。 */
const authState = vi.hoisted(() => ({
  user: null as { id: number } | null,
  ready: true,
  sessionGen: 1,
  workspaceId: "ws-1",
  generation: 1,
  sessionExpired: false,
  staleWorkspace: false,
  error: "",
  isDemo: false,
  canDemoReset: false,
  bootstrap: vi.fn(),
  resetDemoWorkspace: vi.fn(),
}));

vi.mock("../api/client", () => {
  class ApiError extends Error {
    code = "";
    status = 0;
  }
  return { api: vi.fn(), ApiError, newIdempotencyKey: () => "idem" };
});
vi.mock("../stores/auth", () => ({ useAuth: () => authState, useWorkspace: () => authState }));
vi.mock("../stores/focus", () => ({
  useFocus: () => ({ isActive: false, refresh: vi.fn(), startTicking: vi.fn() }),
}));
vi.mock("../stores/notifications", () => ({
  useNotifications: () => ({ startPolling: vi.fn(), stopPolling: vi.fn() }),
}));
vi.mock("../stores/preferences", () => ({
  usePreferences: () => ({ weekInfo: { label: "" }, prefs: { term_start_monday: false } }),
}));
vi.mock("../stores/theme", async () => {
  const { ref } = await import("vue");
  return { useTheme: () => ({ resolved: ref("light"), toggleTheme: vi.fn() }) };
});
vi.mock("../stores/sync", () => ({
  useSync: () => ({
    init: vi.fn(),
    status: "idle",
    statusLabel: "运行状态",
    unreadConflictCount: 0,
    openDrawer: vi.fn(),
  }),
}));
vi.mock("../offline/network", () => ({ getAuthSessionGen: () => 1 }));

import { api } from "../api/client";
import AppShell from "./AppShell.vue";

const mockedApi = vi.mocked(api);
const Blank = { template: "<div />" };

const PROJECT_SOURCE = { kind: "file", source_id: "28", version: "73", mode: "default", title: "申请规定" };
const SESSION_DETAIL = {
  kind: "session",
  citation_id: "s-501-2",
  citation_no: 2,
  scope: "project",
  title: "会话资料",
  source_conversation_id: 31,
  source_message_id: 706,
  role: "user",
  quote: "我记录的申请时间是本周五。",
  locator_text: "会话消息",
  accessible: true,
  masked: false,
};

function backend(): string[] {
  const paths: string[] = [];
  mockedApi.mockImplementation((async (path: string) => {
    paths.push(path);
    if (path === "/projects") {
      return { items: [{ id: 1, name: "项目一", description: "", is_default: true, revision: 1, created_at: "", updated_at: "" }] };
    }
    if (path === "/conversations?project_id=1") {
      return {
        items: [
          {
            id: 36,
            scope: "project",
            context_mode: "per_turn",
            project_id: 1,
            title: "项目会话",
            created_at: "",
            last_message_at: "",
            message_count: 0,
          },
        ],
      };
    }
    if (path === "/projects/1/sources") return { project_id: 1, revision: 4, items: [PROJECT_SOURCE] };
    if (path.startsWith("/sources/")) return SESSION_DETAIL;
    return { items: [] };
  }) as never);
  return paths;
}

async function settle(): Promise<void> {
  for (let i = 0; i < 6; i += 1) await flushPromises();
}

const wrappers: ReturnType<typeof mount>[] = [];
let pinia = createPinia();

async function mountShell(path: string): Promise<{ wrapper: ReturnType<typeof mount>; router: Router }> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "today", component: Blank },
      { path: "/assistant", name: "assistant", component: Blank },
      { path: "/assistant/:id", name: "assistant-detail", component: Blank },
      { path: "/p/:projectId", name: "project-home", component: Blank },
      { path: "/p/:projectId/c/:id", name: "project-conversation", component: Blank },
      { path: "/settings/:tab", name: "settings", component: Blank },
    ],
  });
  await router.push(path);
  await router.isReady();
  const wrapper = mount(AppShell, {
    global: {
      plugins: [router, pinia],
      stubs: {
        CommandPalette: true,
        NotificationDrawer: true,
        SyncConflictDrawer: true,
        FocusBar: true,
        WorkspaceSubnav: true,
      },
    },
  });
  wrappers.push(wrapper);
  await settle();
  return { wrapper, router };
}

beforeEach(() => {
  pinia = createPinia();
  setActivePinia(pinia);
  mockedApi.mockReset();
  localStorage.clear();
  authState.user = { id: 1 };
  authState.workspaceId = "ws-1";
  authState.generation = 1;
});

afterEach(() => {
  while (wrappers.length > 0) wrappers.pop()?.unmount();
});

describe("AppShell 按需面板 · 引用深链（F02-03 §3.6 / O-001）", () => {
  it("opens the sources tab for a session citation and requests it as a string with project_id", async () => {
    const paths = backend();
    const { wrapper } = await mountShell("/p/1/c/36?citation=s-501-2");

    expect(wrapper.find('[data-testid="folio-side-panel"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="panel-tab-sources"]').attributes("aria-selected")).toBe("true");
    expect(paths).toContain("/sources/s-501-2?project_id=1");
    expect(wrapper.find('[data-testid="source-session-title"]').text()).toBe("会话资料");
    expect(wrapper.find('[data-testid="source-session-quote"]').text()).toContain("我记录的申请时间是本周五。");
    expect(wrapper.find('[data-testid="source-open-reader-btn"]').exists()).toBe(false);
  });

  it("keeps a numeric citation ID as a string in the request path", async () => {
    const paths = backend();
    const { wrapper } = await mountShell("/p/1/c/36?citation=91");

    expect(paths).toContain("/sources/91?project_id=1");
    expect(wrapper.find('[data-testid="folio-side-panel"]').exists()).toBe(true);
  });

  it("does not open the panel or request anything for an invalid citation ID", async () => {
    const paths = backend();
    const { wrapper } = await mountShell("/p/1/c/36?citation=s-abc");

    expect(paths.some((path) => path.startsWith("/sources/"))).toBe(false);
    expect(wrapper.find('[data-testid="folio-side-panel"]').exists()).toBe(false);

    // 手动展开：资料页签显示三态数量与最终清单
    await wrapper.find('[data-testid="panel-toggle-btn"]').trigger("click");
    await settle();
    expect(wrapper.find('[data-testid="folio-side-panel"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="panel-tab-materials"]').attributes("aria-selected")).toBe("true");
    expect(wrapper.text()).toContain("已选 1 项");
    expect(wrapper.text()).toContain("本轮将提交 1 项");
  });

  it("omits project_id on a legacy route", async () => {
    const paths = backend();
    await mountShell("/assistant/10?citation=91");

    expect(paths).toContain("/sources/91");
    expect(paths.some((path) => path.startsWith("/sources/91?"))).toBe(false);
  });

  it("closes the panel when the citation is cleared", async () => {
    backend();
    const { wrapper, router } = await mountShell("/p/1/c/36?citation=s-501-2");

    await wrapper.find('[aria-label="关闭来源"]').trigger("click");
    await settle();

    expect(router.currentRoute.value.query.citation).toBeUndefined();
    expect(wrapper.find('[data-testid="folio-side-panel"]').exists()).toBe(false);
  });
});
