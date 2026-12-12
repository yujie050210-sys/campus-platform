import "fake-indexeddb/auto";
import { afterEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { mount, flushPromises } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import { ElMessage } from "element-plus";
import AssistantPage from "../../views/AssistantPage.vue";
import { cleanupOfflineTestEnv, setNavigatorOnline } from "./testHelpers";

function makeAssistantRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/assistant", component: AssistantPage },
      { path: "/assistant/:id", component: AssistantPage },
      { path: "/library", component: { template: "<div>library</div>" } },
    ],
  });
}

describe("h7: AI Assistant offline degradation & zero auto-resend on reconnect", () => {
  afterEach(async () => {
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv();
  });

  it("shows offline banner & /library link, disables send & 8 quick buttons, preserves draft including in-flight failure, and zero auto-resend on online", async () => {
    const aiWriteUrls: string[] = [];
    let shouldFailMessagePost = false;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (
        method === "POST" &&
        (/\/conversations\/\d+\/messages(?:\/stream)?$/.test(url) || url.endsWith("/api/v1/agent/runs"))
      ) {
        aiWriteUrls.push(url);
        if (shouldFailMessagePost) {
          throw new TypeError("Failed to fetch mid-flight");
        }
      }
      if (url.endsWith("/api/v1/conversations") && method === "GET") {
        return new Response(JSON.stringify({ items: [] }), { status: 200 });
      }
      if (url.endsWith("/api/v1/conversations") && method === "POST") {
        return new Response(
          JSON.stringify({
            id: 77,
            scope: "campus",
            title: "新会话",
            created_at: "2026-11-24T00:00:00Z",
            last_message_at: "2026-11-24T00:00:00Z",
            message_count: 0,
          }),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 200 });
    }) as never;

    const r = makeAssistantRouter();
    await r.push("/assistant");
    await r.isReady();
    setNavigatorOnline(true, false);

    const wrapper = mount(AssistantPage, {
      global: { plugins: [r] },
    });
    await flushPromises();

    // 1. Mid-flight network error restores draft intact
    shouldFailMessagePost = true;
    const textarea = wrapper.find("textarea.composer-input");
    await textarea.setValue("在途提问草稿内容");
    await wrapper.find("form.composer").trigger("submit.prevent");
    await flushPromises();
    expect((textarea.element as HTMLTextAreaElement).value).toBe("在途提问草稿内容");

    // 2. Switch offline -> banner visible, /library link present, send + 8 quick chips disabled, draft preserved
    shouldFailMessagePost = false;
    setNavigatorOnline(false, true);
    await nextTick();
    await flushPromises();

    const banner = wrapper.find(".assistant-offline-banner");
    expect(banner.exists()).toBe(true);
    expect(banner.text()).toContain("当前已离线");
    const libLink = banner.find('a[href="/library"]');
    expect(libLink.exists()).toBe(true);

    const sendBtn = wrapper.find("button.send-btn");
    expect((sendBtn.element as HTMLButtonElement).disabled).toBe(true);

    const chips = wrapper.findAll("button.service-chip");
    expect(chips.length).toBe(8);
    for (const chip of chips) {
      expect((chip.element as HTMLButtonElement).disabled).toBe(true);
    }

    await textarea.setValue("离线保留的完整草稿");
    await wrapper.find("form.composer").trigger("submit.prevent");
    await flushPromises();

    // 3. Online event -> banner gone, manual prompt shown, AI write endpoints delta === 0
    const countBeforeReconnect = aiWriteUrls.length;
    const infoSpy = vi.spyOn(ElMessage, "info").mockImplementation((() => {}) as never);
    setNavigatorOnline(true, true);
    await nextTick();
    await flushPromises();

    expect(wrapper.find(".assistant-offline-banner").exists()).toBe(false);
    expect((wrapper.find("button.send-btn").element as HTMLButtonElement).disabled).toBe(false);
    expect((textarea.element as HTMLTextAreaElement).value).toBe("离线保留的完整草稿");
    expect(aiWriteUrls.length - countBeforeReconnect).toBe(0);
    expect(infoSpy).toHaveBeenCalledWith("网络已恢复，可点击发送继续提问");

    wrapper.unmount();
  });
});
