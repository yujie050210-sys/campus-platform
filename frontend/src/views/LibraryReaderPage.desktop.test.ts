import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import {
  libraryFileUrl,
  onUnauthorized,
  reconcileDesktopRuntimeConfig,
  resetDesktopClientStateForTests,
  setDesktopBearerToken,
} from "../api/client";

const { getDocumentMock } = vi.hoisted(() => ({
  getDocumentMock: vi.fn(),
}));

vi.mock("pdfjs-dist", () => ({
  GlobalWorkerOptions: { workerSrc: "" },
  AnnotationMode: { DISABLE: 0 },
  getDocument: getDocumentMock,
}));

vi.mock("pdfjs-dist/build/pdf.worker.min.mjs?url", () => ({
  default: "/mock-pdf-worker.js",
}));

import PdfHighlightViewer from "../components/library/PdfHighlightViewer.vue";

describe("M4-A LibraryReaderPage.desktop & PdfHighlightViewer (V7 desktop Bearer PDF + D10 security)", () => {
  afterEach(() => {
    resetDesktopClientStateForTests();
    onUnauthorized(() => {});
    getDocumentMock.mockReset();
    vi.restoreAllMocks();
  });

  it("derives desktop absolute PDF file URL, passes withCredentials:false + zero JS Bearer + D10 flags, and triggers unauthorized on 401", async () => {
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
    setDesktopBearerToken("pdf-bearer-token");

    const url = libraryFileUrl(42, 9);
    expect(url).toBe("https://api.campus.edu/api/v1/library/42/file?version=9");

    const unauthSpy = vi.fn();
    onUnauthorized(unauthSpy);

    const err401 = Object.assign(new Error("Unexpected server response (401)"), { status: 401 });
    getDocumentMock.mockReturnValueOnce({
      promise: Promise.reject(err401),
      destroy: vi.fn(),
    });

    const wrapper = mount(PdfHighlightViewer, {
      props: {
        docId: 42,
        versionId: 9,
        fileUrl: url,
      },
    });
    await flushPromises();

    expect(getDocumentMock).toHaveBeenCalledTimes(1);
    const params = getDocumentMock.mock.calls[0][0];
    expect(params.url).toBe("https://api.campus.edu/api/v1/library/42/file?version=9");
    expect(params.withCredentials).toBe(false);
    // Golf §2：首版原生认证桥关闭，JS 不向 pdf.js 注入明文 Bearer 头
    expect(params.httpHeaders).toBeUndefined();
    // M3-D D10 security params remain intact
    expect(params.isEvalSupported).toBe(false);
    expect(params.enableXfa).toBe(false);
    expect(params.isOffscreenCanvasSupported).toBe(false);
    expect(unauthSpy).toHaveBeenCalledTimes(1);

    wrapper.unmount();
  });
});
