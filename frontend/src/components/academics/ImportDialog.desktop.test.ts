import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import {
  reconcileDesktopRuntimeConfig,
  resetDesktopClientStateForTests,
  setDesktopBearerToken,
} from "../../api/client";
import ImportDialog from "./ImportDialog.vue";

describe("M4-A ImportDialog.desktop (V7 authenticated Blob template download)", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    resetDesktopClientStateForTests();
    vi.restoreAllMocks();
  });

  it("intercepts template download click on desktop and fetches Blob via apiOrigin + credentials:omit + redirect:error + zero JS Bearer", async () => {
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
    setDesktopBearerToken("tpl-bearer");

    const fetchSpy = vi.fn().mockResolvedValue(
      new Response(new Blob(["xlsx-bytes"]), {
        status: 200,
        headers: {
          "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        },
      }),
    );
    globalThis.fetch = fetchSpy as unknown as typeof fetch;

    const createObjUrl = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mock-tpl");
    const revokeObjUrl = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    const wrapper = mount(ImportDialog, {
      props: {
        modelValue: true,
        defaultKind: "schedule",
      },
      global: {
        stubs: {
          ElDialog: {
            template: "<div><slot /><slot name='footer' /></div>",
          },
        },
      },
    });
    await flushPromises();

    const link = wrapper.find('[data-testid="download-template-link"]');
    expect(link.exists()).toBe(true);
    expect(link.attributes("href")).toBe("https://api.campus.edu/api/v1/academics/templates/schedule");

    await link.trigger("click");
    await flushPromises();

    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [url, init] = fetchSpy.mock.calls[0];
    expect(url).toBe("https://api.campus.edu/api/v1/academics/templates/schedule");
    expect((init as RequestInit).credentials).toBe("omit");
    expect((init as RequestInit).redirect).toBe("error");
    // Golf §2：首版原生认证桥关闭，JS 不附带明文 Bearer 头
    expect(((init as RequestInit).headers as Record<string, string>).Authorization).toBeUndefined();
    expect(createObjUrl).toHaveBeenCalled();
    expect(revokeObjUrl).toHaveBeenCalled();

    wrapper.unmount();
  });
});
