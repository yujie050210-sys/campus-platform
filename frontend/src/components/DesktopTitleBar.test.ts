import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import DesktopTitleBar from "./DesktopTitleBar.vue";

function installMockTitleBarTauri() {
  const listeners = new Map<string, (evt: { payload: any }) => void>();
  const win = {
    startDragging: vi.fn().mockResolvedValue(undefined),
    minimize: vi.fn().mockResolvedValue(undefined),
    toggleMaximize: vi.fn().mockResolvedValue(undefined),
    close: vi.fn().mockResolvedValue(undefined),
    isMaximized: vi.fn().mockResolvedValue(false),
  };
  window.__TAURI__ = {
    core: { invoke: vi.fn() },
    event: {
      listen: vi.fn(async (name: string, fn: any) => {
        listeners.set(name, fn);
        return () => {
          listeners.delete(name);
        };
      }),
    },
    window: { getCurrentWindow: () => win },
  };
  return { win, listeners };
}

describe("M4-A DesktopTitleBar (P2-12 no data-tauri-drag-region, explicit mousedown/dblclick & external link block)", () => {
  afterEach(() => {
    delete window.__TAURI__;
    vi.restoreAllMocks();
  });

  it("does not render on Web runtime", () => {
    setActivePinia(createPinia());
    const wrapper = mount(DesktopTitleBar);
    expect(wrapper.find('[data-testid="desktop-titlebar"]').exists()).toBe(false);
  });

  it("renders without data-tauri-drag-region, handles explicit drag/dblclick/5 controls & blocked external link copy", async () => {
    setActivePinia(createPinia());
    const { win, listeners } = installMockTitleBarTauri();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    const wrapper = mount(DesktopTitleBar);
    await flushPromises();

    // P2-12 hard assertion: ZERO data-tauri-drag-region in DOM
    expect(wrapper.html()).not.toContain("data-tauri-drag-region");

    const bar = wrapper.find('[data-testid="desktop-titlebar"]');
    expect(bar.exists()).toBe(true);

    // Explicit left-click mousedown (detail=1) triggers startDragging
    await bar.trigger("mousedown", { button: 0, detail: 1 });
    expect(win.startDragging).toHaveBeenCalledTimes(1);

    // Interactive control mousedown does NOT trigger startDragging
    await wrapper.find('[data-testid="titlebar-minimize"]').trigger("mousedown", { button: 0, detail: 1 });
    expect(win.startDragging).toHaveBeenCalledTimes(1);

    // Double-click triggers custom toggleMaximize (not internal_toggle_maximize)
    await bar.trigger("dblclick");
    await flushPromises();
    expect(win.toggleMaximize).toHaveBeenCalledTimes(1);

    // Buttons call minimize / toggleMaximize / close
    await wrapper.find('[data-testid="titlebar-minimize"]').trigger("click");
    await wrapper.find('[data-testid="titlebar-maximize"]').trigger("click");
    await wrapper.find('[data-testid="titlebar-close"]').trigger("click");
    await flushPromises();

    expect(win.minimize).toHaveBeenCalledTimes(1);
    expect(win.toggleMaximize).toHaveBeenCalledTimes(2);
    expect(win.close).toHaveBeenCalledTimes(1);

    // External link blocked banner + copy button
    listeners.get("desktop://external-link-blocked")?.({ payload: { url: "https://evil.example/a" } });
    await flushPromises();
    expect(wrapper.find('[data-testid="external-link-blocked-bar"]').text()).toContain(
      "https://evil.example/a",
    );
    await wrapper.find('[data-testid="copy-blocked-link-btn"]').trigger("click");
    expect(writeText).toHaveBeenCalledWith("https://evil.example/a");

    wrapper.unmount();
  });
});
