import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";
import {
  reconcileDesktopRuntimeConfig,
  resetDesktopClientStateForTests,
} from "../api/client";
import { clearLastUser, readLastUser, saveLastUser } from "../offline/network";
import { useAuth } from "../stores/auth";
import PrivacyPage from "./PrivacyPage.vue";

describe("M4-A PrivacyPage.desktop (export via apiBlob + passwordless scope delete cleanup)", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    clearLastUser();
    delete window.__TAURI__;
    resetDesktopClientStateForTests();
    vi.restoreAllMocks();
  });

  it("exports data via desktop apiBlob with credentials:omit & zero JS Bearer, and submits passwordless scopes delete + clears last_user", async () => {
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

    const user = {
      id: 5,
      username: "local-owner",
      role: "student" as const,
      display_name: "Owner 5",
      department: "CS",
      grade: "2023级",
    };
    const auth = useAuth();
    auth.user = user;
    auth.workspaceId = "ws-desk-5";
    auth.generation = 1;
    saveLastUser(user, false, { workspace_id: "ws-desk-5", generation: 1 });

    const createObjUrl = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mock-export");
    const revokeObjUrl = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    const deletePayloads: unknown[] = [];
    const fetchSpy = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/privacy/export")) {
        return new Response(JSON.stringify({ exported: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/privacy/delete-request")) {
        deletePayloads.push(init?.body ? JSON.parse(String(init.body)) : null);
        return new Response(
          JSON.stringify({
            ok: true,
            scopes: ["personal_documents", "conversations", "study", "academics"],
            removed: { personal_documents: 0, conversations: 0, study: 0 },
            generation: 2,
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

    // 1) Export via apiBlob (no plaintext Bearer injected by JS)
    const exportBtn = wrapper.findAll("button").find((b) => b.text().includes("下载 JSON"))!;
    await exportBtn.trigger("click");
    await flushPromises();

    const exportCall = fetchSpy.mock.calls.find(([u]) => String(u).includes("/privacy/export"));
    expect(exportCall).toBeDefined();
    expect(String(exportCall![0])).toBe("https://api.campus.edu/api/v1/privacy/export");
    expect((exportCall![1] as RequestInit).credentials).toBe("omit");
    expect(((exportCall![1] as RequestInit).headers as Record<string, string>).Authorization).toBeUndefined();
    expect(createObjUrl).toHaveBeenCalled();
    expect(revokeObjUrl).toHaveBeenCalled();

    // 2) Delete request without password -> sends { scopes, confirm: true }, updates generation, clears last_user
    expect(wrapper.find('input[type="password"]').exists()).toBe(false);
    for (const input of wrapper.findAll(".scope-list input")) await input.setValue(true);
    const confirmCheckbox = wrapper.findAll('input[type="checkbox"]').at(-1)!;
    await confirmCheckbox.setValue(true);
    await wrapper.find("button.btn-danger").trigger("click");
    const deleteBtn = wrapper.findAll("button").find((b) => b.text().includes("执行清理"))!;
    await deleteBtn.trigger("click");
    await flushPromises();

    expect(deletePayloads).toEqual([
      {
        scopes: ["personal_documents", "conversations", "study", "academics"],
        confirm: true,
      },
    ]);
    expect(auth.generation).toBe(2);
    expect(readLastUser()).toBeNull();
    wrapper.unmount();
  });
});
