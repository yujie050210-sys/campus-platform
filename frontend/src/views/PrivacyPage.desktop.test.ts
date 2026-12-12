import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import {
  reconcileDesktopRuntimeConfig,
  resetDesktopClientStateForTests,
  setDesktopAuthCredential,
} from "../api/client";
import { clearLastUser, readLastUser, saveLastUser } from "../offline/network";
import { useAuth } from "../stores/auth";
import PrivacyPage from "./PrivacyPage.vue";

describe("M4-A PrivacyPage.desktop (V7 export via apiBlob + crash-consistent CAS delete cleanup)", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    clearLastUser();
    delete window.__TAURI__;
    resetDesktopClientStateForTests();
    vi.restoreAllMocks();
  });

  it("exports data via desktop apiBlob with Bearer + credentials:omit and clears last_user BEFORE CAS clear_token on privacy deletion", async () => {
    setActivePinia(createPinia());
    resetDesktopClientStateForTests({
      desktopMode: true,
      frontendBuildOrigin: "https://api.campus.edu",
    });
    reconcileDesktopRuntimeConfig({
      api_origin: "https://api.campus.edu",
      mode: "production",
      acceptance_build: false,
      desktop_origin: "http://tauri.localhost",
      realm_changed: false,
      previous_api_origin: null,
      global_shortcut: "Alt+Space",
      shortcut_registered: true,
      app_version: "0.1.0",
    });
    const sha = "c".repeat(64);
    setDesktopAuthCredential({ token: "priv-tok", tokenSha256: sha, gen: 4 });

    const user = {
      id: 5,
      username: "stu5",
      role: "student" as const,
      display_name: "Stu 5",
      department: "CS",
      grade: "2023",
    };
    const auth = useAuth();
    auth.user = user;
    saveLastUser(user, false, sha);

    const clearOrder: string[] = [];
    const invoke = vi.fn(async (cmd: string) => {
      if (cmd === "desktop_auth_clear_token") {
        clearOrder.push(`clear_token:lastUserPresent=${Boolean(readLastUser())}`);
        return { cleared: true, gen: 5 };
      }
      return {};
    });
    window.__TAURI__ = {
      core: { invoke: invoke as unknown as NonNullable<Window["__TAURI__"]>["core"]["invoke"] },
      event: { listen: vi.fn().mockResolvedValue(() => {}) },
      window: {
        getCurrentWindow: () => ({
          startDragging: vi.fn(),
          minimize: vi.fn(),
          toggleMaximize: vi.fn(),
          close: vi.fn(),
          isMaximized: vi.fn(),
        }),
      },
    };

    const createObjUrl = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mock-export");
    const revokeObjUrl = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    const fetchSpy = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/privacy/export")) {
        return new Response(JSON.stringify({ exported: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/privacy/delete-request")) {
        return new Response(
          JSON.stringify({
            ok: true,
            scopes: ["personal_documents", "conversations", "study", "academics"],
            removed: { personal_documents: 0, conversations: 0, study: 0 },
          }),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 200 });
    });
    globalThis.fetch = fetchSpy as unknown as typeof fetch;

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/privacy", component: PrivacyPage }],
    });
    await router.push("/privacy");

    const wrapper = mount(PrivacyPage, { global: { plugins: [router] } });

    // 1) Export via apiBlob
    const exportBtn = wrapper.findAll("button").find((b) => b.text().includes("下载 JSON"))!;
    await exportBtn.trigger("click");
    await flushPromises();

    const exportCall = fetchSpy.mock.calls.find(([u]) => String(u).includes("/privacy/export"));
    expect(exportCall).toBeDefined();
    expect(String(exportCall![0])).toBe("https://api.campus.edu/api/v1/privacy/export");
    expect((exportCall![1] as RequestInit).credentials).toBe("omit");
    expect(((exportCall![1] as RequestInit).headers as Record<string, string>).Authorization).toBe(
      "Bearer priv-tok",
    );
    expect(createObjUrl).toHaveBeenCalled();
    expect(revokeObjUrl).toHaveBeenCalled();

    // 2) Delete request -> clearLastUser FIRST, CAS clear_token SECOND
    await wrapper.find('input[type="password"]').setValue("student123456");
    const confirmCheckbox = wrapper.findAll('input[type="checkbox"]').at(-1)!;
    await confirmCheckbox.setValue(true);
    const deleteBtn = wrapper.findAll("button").find((b) => b.text().includes("执行清理"))!;
    await deleteBtn.trigger("click");
    await flushPromises();

    expect(clearOrder).toEqual(["clear_token:lastUserPresent=false"]);
    expect(invoke).toHaveBeenCalledWith("desktop_auth_clear_token", {
      origin: "https://api.campus.edu",
      expectedTokenSha256: sha,
      expectedGen: 4,
    });
    wrapper.unmount();
  });
});
