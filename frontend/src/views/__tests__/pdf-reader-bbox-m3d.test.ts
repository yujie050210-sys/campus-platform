import "fake-indexeddb/auto";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createMemoryHistory, createRouter } from "vue-router";
import type { ReaderDocument, SourceDetail } from "../../api/types";
import { cacheReaderDocument } from "../../offline/bm25";
import { openUserDb } from "../../offline/db";
import { getOfflinePdfBlob, saveOfflinePdfBlob } from "../../offline/repository";
import {
  cleanupOfflineTestEnv,
  freshTestPinia,
  setNavigatorOnline,
  trackTestUserId,
} from "../../offline/__tests__/testHelpers";

const { getDocumentMock, mockState } = vi.hoisted(() => ({
  getDocumentMock: vi.fn(),
  mockState: {
    renderCancelled: false,
    destroyed: false,
  },
}));

vi.mock("pdfjs-dist", () => ({
  GlobalWorkerOptions: { workerSrc: "" },
  AnnotationMode: { DISABLE: 0, ENABLE: 1 },
  getDocument: getDocumentMock,
}));

vi.mock("pdfjs-dist/build/pdf.worker.min.mjs?url", () => ({
  default: "/assets/pdf.worker.min.mjs",
}));

import PdfHighlightViewer, {
  computeBboxOverlayRect,
  type PdfViewportLike,
} from "../../components/library/PdfHighlightViewer.vue";
import SourceDrawer from "../../components/SourceDrawer.vue";
import LibraryReaderPage from "../LibraryReaderPage.vue";

function makePdfReaderDoc(overrides?: Partial<ReaderDocument["version"]> & { sections?: ReaderDocument["sections"] }): ReaderDocument {
  return {
    id: 101,
    title: "计算机网络讲义",
    category: "课程资料",
    scope: "personal",
    is_demo: false,
    applies: true,
    applies_reason: "",
    version: {
      id: 1011,
      document_id: 101,
      version_no: 1,
      status: "ready",
      publisher: "本人",
      source_url: "",
      file_name: "net.pdf",
      file_type: "pdf",
      published_at: "2026-11-30T00:00:00Z",
      effective_at: "2026-11-30T00:00:00Z",
      expires_at: null,
      departments: [],
      grades: [],
      chunk_count: 1,
      embedding_dimension: 0,
      build_state: "done",
      needs_ocr: false,
      error_message: "",
      withdraw_reason: "",
      is_demo: false,
      created_at: "2026-11-30T00:00:00Z",
      parser_version: "pdfplumber-v1",
      has_pdf_file: true,
      pdf_page_count: 10,
      pdf_preview_allowed: true,
      ...(overrides ?? {}),
    },
    versions: [
      { id: 1011, version_no: 1, status: "ready", effective_at: null, departments: [], grades: [], chunk_count: 1 },
      { id: 1012, version_no: 2, status: "ready", effective_at: null, departments: [], grades: [], chunk_count: 1 },
    ],
    previous_version_no: null,
    version_changes: [],
    sections: overrides?.sections ?? [
      {
        id: "sec-1",
        heading: "第 1 章 概述",
        paragraphs: [
          {
            id: 1001,
            text: "TCP 三次握手建立可靠连接。",
            page: 1,
            locator_text: "第 1 页",
            cited: 0,
            hit: false,
            locator: {
              page: 1,
              bbox: [50, 100, 300, 140],
              page_width: 600,
              page_height: 800,
            },
          },
        ],
      },
    ],
    paragraph_count: overrides?.sections ? overrides.sections.length : 1,
    notice: "",
  };
}

/**
 * 合成符合 PDF 1.4 规范且包含精确 xref 字节偏移的恶意测试 PDF：
 * 注入 /OpenAction(/JavaScript)、/AA(/Launch)、/Names(/JavaScript + /EmbeddedFiles)、
 * /AcroForm(/XFA) 与外链 /Annot(/URI https://evil.example/leak)。
 */
function buildSyntheticMaliciousPdf(): Uint8Array {
  const enc = new TextEncoder();
  const chunks: Uint8Array[] = [];
  let offset = 0;
  const pushStr = (s: string) => {
    const bytes = enc.encode(s);
    chunks.push(bytes);
    offset += bytes.byteLength;
  };

  pushStr("%PDF-1.4\n");
  const offsets: number[] = [0];
  const contentStream = "BT /F1 12 Tf 72 720 Td (Safe Rendered Text) Tj ET";
  const objects = [
    // 1: Catalog with OpenAction JS, AA Launch, Names JS/EmbeddedFiles, AcroForm XFA
    `1 0 obj\n<< /Type /Catalog /Pages 2 0 R /OpenAction << /S /JavaScript /JS (globalThis.__m3d_malicious_pdf_executed = true; eval('window.__pwn=1'); alert('xss');) >> /AA << /O << /S /Launch /F (calc.exe) >> >> /AcroForm << /XFA (<xdp:xdp/>) >> /Names << /JavaScript << /Names [(init) << /S /JavaScript /JS (globalThis.__m3d_malicious_pdf_executed = true; new Function('return 1')()) >>] >> /EmbeddedFiles << /Names [(payload.txt) 6 0 R] >> >> >>\nendobj\n`,
    // 2: Pages
    `2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n`,
    // 3: Page with external URI link annotation
    `3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R /Annots [7 0 R] >>\nendobj\n`,
    // 4: Page content stream
    `4 0 obj\n<< /Length ${enc.encode(contentStream).byteLength} >>\nstream\n${contentStream}\nendstream\nendobj\n`,
    // 5: Standard Type1 Font
    `5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n`,
    // 6: EmbeddedFiles file spec
    `6 0 obj\n<< /Type /Filespec /F (payload.txt) >>\nendobj\n`,
    // 7: External URI annotation
    `7 0 obj\n<< /Type /Annot /Subtype /Link /Rect [50 650 300 700] /A << /S /URI /URI (https://evil.example/leak) >> >>\nendobj\n`,
  ];

  for (const obj of objects) {
    offsets.push(offset);
    pushStr(obj);
  }

  const xrefOffset = offset;
  pushStr(`xref\n0 ${objects.length + 1}\n`);
  pushStr("0000000000 65535 f \n");
  for (let i = 1; i <= objects.length; i += 1) {
    pushStr(`${String(offsets[i]).padStart(10, "0")} 00000 n \n`);
  }
  pushStr(`trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xrefOffset}\n%%EOF\n`);

  const merged = new Uint8Array(offset);
  let pos = 0;
  for (const c of chunks) {
    merged.set(c, pos);
    pos += c.byteLength;
  }
  return merged;
}

function makeMockCanvas2dContext() {
  const noop = () => {};
  return {
    canvas: { width: 600, height: 800 },
    save: noop,
    restore: noop,
    transform: noop,
    setTransform: noop,
    resetTransform: noop,
    getTransform: () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }),
    scale: noop,
    translate: noop,
    rotate: noop,
    beginPath: noop,
    closePath: noop,
    moveTo: noop,
    lineTo: noop,
    bezierCurveTo: noop,
    quadraticCurveTo: noop,
    arc: noop,
    rect: noop,
    clip: noop,
    fill: noop,
    stroke: noop,
    fillRect: noop,
    strokeRect: noop,
    clearRect: noop,
    fillText: noop,
    strokeText: noop,
    measureText: () => ({ width: 40 }),
    setLineDash: noop,
    getLineDash: () => [],
    drawImage: noop,
    createImageData: (w: number, h: number) => ({ data: new Uint8ClampedArray(w * h * 4), width: w, height: h }),
    getImageData: (_x: number, _y: number, w: number, h: number) => ({
      data: new Uint8ClampedArray(Math.max(1, w) * Math.max(1, h) * 4),
      width: w,
      height: h,
    }),
    putImageData: noop,
    createLinearGradient: () => ({ addColorStop: noop }),
    createRadialGradient: () => ({ addColorStop: noop }),
    createPattern: () => ({}),
    fillStyle: "#000",
    strokeStyle: "#000",
    filter: "none",
    imageSmoothingEnabled: true,
    font: "12px sans-serif",
    globalAlpha: 1,
    globalCompositeOperation: "source-over",
    lineWidth: 1,
    lineCap: "butt",
    lineJoin: "miter",
    miterLimit: 10,
  };
}

function setupMockPdfDoc(numPages = 3) {
  mockState.renderCancelled = false;
  mockState.destroyed = false;

  getDocumentMock.mockImplementation(() => {
    const pdfDoc = {
      numPages,
      getPage: vi.fn(async (pageNum: number) => ({
        pageNumber: pageNum,
        rotate: 0,
        getViewport: ({ scale, rotation = 0 }: { scale: number; rotation?: number }) => {
          const w = 600 * scale;
          const h = 800 * scale;
          return {
            width: rotation % 180 === 0 ? w : h,
            height: rotation % 180 === 0 ? h : w,
            viewBox: [0, 0, 600, 800],
            convertToViewportRectangle: ([x1, y1, x2, y2]: [number, number, number, number]) => [
              x1 * scale,
              (800 - y1) * scale,
              x2 * scale,
              (800 - y2) * scale,
            ],
          };
        },
        render: vi.fn(() => ({
          promise: Promise.resolve(),
          cancel: () => {
            mockState.renderCancelled = true;
          },
        })),
      })),
      destroy: vi.fn(async () => {
        mockState.destroyed = true;
      }),
    };
    return {
      promise: Promise.resolve(pdfDoc),
      destroy: vi.fn(async () => {
        mockState.destroyed = true;
      }),
    };
  });
}

describe("M3-D PDF Reader Pre-Check Gate (V6a), Bbox Rotation/CropBox, Malicious PDF Behavior (V6b) & SourceDrawer", () => {
  beforeEach(() => {
    freshTestPinia();
    setNavigatorOnline(true, false);
    getDocumentMock.mockReset();
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
      (() => makeMockCanvas2dContext()) as unknown as HTMLCanvasElement["getContext"],
    );
  });

  afterEach(async () => {
    vi.restoreAllMocks();
    await cleanupOfflineTestEnv([301, 302, 303]);
  });

  it("V6a P1-6: blocks 501-page text-only-on-page-1 & zero-chunk PDFs BEFORE calling pdfjsLib.getDocument()", async () => {
    const doc501 = makePdfReaderDoc({
      pdf_page_count: 501,
      pdf_preview_allowed: false,
      chunk_count: 1,
    });
    const docZeroChunk = makePdfReaderDoc({
      id: 102,
      pdf_page_count: null,
      pdf_preview_allowed: false,
      chunk_count: 0,
      sections: [],
    });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/library/101")) {
        return new Response(JSON.stringify(doc501), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/v1/library/102")) {
        return new Response(JSON.stringify(docZeroChunk), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 404 });
    });

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/library", component: { template: "<div />" } },
        { path: "/library/:docId", component: LibraryReaderPage },
      ],
    });

    // Case 1: 501-page PDF with text only on page 1 -> MUST NOT invoke getDocument()
    await router.push("/library/101?view=pdf&page=1");
    await router.isReady();
    const w501 = mount(LibraryReaderPage, { global: { plugins: [router] } });
    await flushPromises();
    expect(getDocumentMock).toHaveBeenCalledTimes(0);
    expect(w501.find('[data-testid="pdf-preview-blocked-banner"]').text()).toContain("501");
    expect(w501.find('[data-testid="pdf-viewer-canvas"]').exists()).toBe(false);
    w501.unmount();

    // Case 2: zero-chunk / unreadable PDF -> fail-closed, MUST NOT invoke getDocument()
    await router.push("/library/102?view=pdf&page=1");
    const wZero = mount(LibraryReaderPage, { global: { plugins: [router] } });
    await flushPromises();
    expect(getDocumentMock).toHaveBeenCalledTimes(0);
    expect(wZero.find('[data-testid="pdf-preview-blocked-banner"]').exists()).toBe(true);
    expect(wZero.find('[data-testid="pdf-viewer-canvas"]').exists()).toBe(false);
    wZero.unmount();
  });

  it("V6a: accurately maps bbox across 0°/90°/180°/270° & CropBox and gracefully degrades malformed/OOB bbox", () => {
    const makeViewport = (rotation: 0 | 90 | 180 | 270, cropBox: [number, number, number, number]): PdfViewportLike => {
      const [vx0, vy0, vx1, vy1] = cropBox;
      const w = vx1 - vx0;
      const h = vy1 - vy0;
      const mapPoint = (x: number, y: number): [number, number] => {
        const nx = x - vx0;
        const ny = y - vy0;
        if (rotation === 0) return [nx, h - ny];
        if (rotation === 90) return [h - ny, w - nx];
        if (rotation === 180) return [w - nx, ny];
        return [ny, nx];
      };
      return {
        width: rotation % 180 === 0 ? w : h,
        height: rotation % 180 === 0 ? h : w,
        viewBox: cropBox,
        convertToViewportRectangle: ([x1, y1, x2, y2]) => {
          const [p1x, p1y] = mapPoint(x1, y1);
          const [p2x, p2y] = mapPoint(x2, y2);
          return [p1x, p1y, p2x, p2y];
        },
      };
    };

    const cropBox: [number, number, number, number] = [36, 36, 636, 836]; // 600x800 CropBox offset by (36, 36)
    for (const rot of [0, 90, 180, 270] as const) {
      const vp = makeViewport(rot, cropBox);
      const rect = computeBboxOverlayRect([60, 100, 260, 150], 600, 800, vp);
      expect(rect).not.toBeNull();
      expect(rect!.width).toBeGreaterThan(0);
      expect(rect!.height).toBeGreaterThan(0);
      if (rot === 0) {
        expect(rect).toEqual({ left: 60, top: 100, width: 200, height: 50 });
      }
      if (rot === 90 || rot === 270) {
        expect(rect!.width).toBe(50);
        expect(rect!.height).toBe(200);
      }
    }

    // Malformed / NaN / inverted / out-of-bounds bbox -> returns null (scroll to page only, zero box)
    const vp0 = makeViewport(0, [0, 0, 600, 800]);
    expect(computeBboxOverlayRect([NaN, 10, 100, 50], 600, 800, vp0)).toBeNull();
    expect(computeBboxOverlayRect([200, 10, 100, 50], 600, 800, vp0)).toBeNull();
    expect(computeBboxOverlayRect([10, 10, 750, 50], 600, 800, vp0)).toBeNull();
  });

  it("V6b: real pdfjs-dist@4.10.38 renders synthetic malicious PDF with zero JS/eval/alert/window.open/external fetch and zero injected DOM tags", async () => {
    const realPdfjs = await vi.importActual<typeof import("pdfjs-dist")>(
      "pdfjs-dist/legacy/build/pdf.mjs",
    );
    const realWorker = await vi.importActual<Record<string, unknown>>(
      "pdfjs-dist/legacy/build/pdf.worker.mjs",
    );
    realPdfjs.GlobalWorkerOptions.workerSrc = "pdf.worker.mjs";

    // happy-dom/Node 兼容可观测探针：避免 vi.spyOn(globalThis, "eval") 因 Proxy 描述符报 undefined
    const origEval: ((code: string) => unknown) | undefined =
      typeof globalThis.eval === "function" ? globalThis.eval : undefined;
    const evalProbe = vi.fn((code: string) => (origEval ? origEval(code) : undefined));
    const alertProbe = vi.fn();
    const openProbe = vi.fn(() => null);
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    let functionCtorCalls = 0;
    const OrigFunction = globalThis.Function;
    const functionProxy = new Proxy(OrigFunction, {
      construct(target, args, newTarget) {
        functionCtorCalls += 1;
        return Reflect.construct(target, args, newTarget);
      },
      apply(target, thisArg, args) {
        functionCtorCalls += 1;
        return Reflect.apply(target, thisArg, args);
      },
    });
    delete (globalThis as Record<string, unknown>).__m3d_malicious_pdf_executed;
    vi.stubGlobal("pdfjsWorker", realWorker);
    vi.stubGlobal("eval", evalProbe);
    vi.stubGlobal("alert", alertProbe);
    vi.stubGlobal("open", openProbe);
    vi.stubGlobal("Function", functionProxy);

    try {
      const maliciousBytes = buildSyntheticMaliciousPdf();
      // Delegate mocked pdfjs-dist.getDocument to real pdfjs-dist@4.10.38 for this behavior test
      getDocumentMock.mockImplementation((params: Record<string, unknown>) => {
        expect(params.isEvalSupported).toBe(false);
        expect(params.enableXfa).toBe(false);
        expect(params.isOffscreenCanvasSupported).toBe(false);
        return realPdfjs.getDocument({
          ...(params as any),
          useSystemFonts: false,
          verbosity: 0,
        });
      });

      const wrapper = mount(PdfHighlightViewer, {
        props: {
          docId: 999,
          versionId: 1,
          fileUrl: "/api/v1/library/999/file?version=1",
          offlineData: maliciousBytes,
          initialPage: 1,
          highlightBbox: [50, 100, 300, 150],
          highlightPageWidth: 600,
          highlightPageHeight: 800,
        },
      });

      const deadline = Date.now() + 5000;
      while (Date.now() < deadline) {
        await flushPromises();
        if (
          wrapper.find('[data-testid="pdf-page-indicator"]').text() === "1 / 1" &&
          wrapper.find('[data-testid="pdf-bbox-highlight"]').exists()
        ) {
          break;
        }
        await new Promise((r) => setTimeout(r, 15));
      }
      await flushPromises();

      // Hard V6b security assertions
      expect(evalProbe).toHaveBeenCalledTimes(0);
      expect(functionCtorCalls).toBe(0);
      expect(alertProbe).toHaveBeenCalledTimes(0);
      expect(openProbe).toHaveBeenCalledTimes(0);
      expect(fetchSpy).toHaveBeenCalledTimes(0);
      expect((globalThis as Record<string, unknown>).__m3d_malicious_pdf_executed).toBeUndefined();

      // DOM must contain canvas & bbox highlight, and ZERO PDF-injected <a>/<form>/<script>/<iframe>
      expect(wrapper.find('[data-testid="pdf-viewer-canvas"]').exists()).toBe(true);
      expect(wrapper.find('[data-testid="pdf-page-indicator"]').text()).toBe("1 / 1");
      expect(wrapper.find('[data-testid="pdf-bbox-highlight"]').exists()).toBe(true);
      expect(wrapper.find("a").exists()).toBe(false);
      expect(wrapper.find("form").exists()).toBe(false);
      expect(wrapper.find("script").exists()).toBe(false);
      expect(wrapper.find("iframe").exists()).toBe(false);

      wrapper.unmount();
    } finally {
      delete (globalThis as Record<string, unknown>).__m3d_malicious_pdf_executed;
      vi.unstubAllGlobals();
    }
  });

  it("V6a: prioritizes offline PDF blob when cached, shows offline fallback when uncached, clears highlight on version switch, and wires SourceDrawer jump", async () => {
    trackTestUserId(301);
    const db = (await openUserDb(301))!;
    setupMockPdfDoc(4);

    // 1. Offline without cached blob -> renders pdf-offline-fallback & zero getDocument calls
    const offlineEmpty = mount(PdfHighlightViewer, {
      props: {
        docId: 101,
        versionId: 1011,
        fileUrl: "/api/v1/library/101/file?version=1011",
        offlineData: null,
        offline: true,
      },
    });
    await flushPromises();
    expect(offlineEmpty.find('[data-testid="pdf-offline-fallback"]').exists()).toBe(true);
    expect(getDocumentMock).toHaveBeenCalledTimes(0);
    offlineEmpty.unmount();

    // 2. Offline WITH cached blob -> passes data directly to getDocument() & renders canvas + bbox
    const cachedBytes = new Uint8Array([0x25, 0x50, 0x44, 0x46]);
    await saveOfflinePdfBlob(db, {
      doc_id: 101,
      version_id: 1011,
      scope: "personal",
      title: "计算机网络讲义",
      data: cachedBytes,
    });
    const offlineWithBlob = mount(PdfHighlightViewer, {
      props: {
        docId: 101,
        versionId: 1011,
        fileUrl: "/api/v1/library/101/file?version=1011",
        offlineData: cachedBytes,
        initialPage: 2,
        highlightBbox: [50, 100, 300, 140],
        highlightPageWidth: 600,
        highlightPageHeight: 800,
        offline: true,
      },
    });
    await flushPromises();
    expect(getDocumentMock).toHaveBeenCalledTimes(1);
    const callArg = getDocumentMock.mock.calls[0][0] as Record<string, unknown>;
    expect(callArg.data).toBeInstanceOf(Uint8Array);
    expect(callArg.url).toBeUndefined();
    expect(offlineWithBlob.find('[data-testid="pdf-page-indicator"]').text()).toBe("2 / 4");
    expect(offlineWithBlob.find('[data-testid="pdf-bbox-highlight"]').exists()).toBe(true);

    // Switching version clears highlight & destroys previous task cleanly
    await offlineWithBlob.setProps({ versionId: 1012, highlightBbox: null });
    await flushPromises();
    expect(mockState.destroyed).toBe(true);
    expect(offlineWithBlob.find('[data-testid="pdf-bbox-highlight"]').exists()).toBe(false);
    offlineWithBlob.unmount();

    // 3. SourceDrawer jumps to /library/:docId?version=&view=pdf&page=&bbox=
    const sourceDetail: SourceDetail = {
      citation_id: 55,
      citation_no: 1,
      title: "计算机网络讲义",
      publisher: "本人",
      version_no: 1,
      scope: "personal",
      locator: { page: 2, bbox: [50, 100, 300, 140] },
      locator_text: "第 2 页",
      quote: "TCP 三次握手建立可靠连接。",
      accessible: true,
      state: "available",
      withdrawn_reason: "",
      departments: [],
      grades: [],
      is_demo: false,
      document_id: 101,
      version_id: 1011,
    };
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify(sourceDetail), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", component: { template: "<div />" } },
        { path: "/library/:docId", component: { template: "<div />" } },
      ],
    });
    await router.push("/");
    await router.isReady();

    const drawer = mount(SourceDrawer, {
      props: { citationId: 55 },
      global: { plugins: [router] },
    });
    await flushPromises();
    const openBtn = drawer.find('[data-testid="source-open-reader-btn"]');
    expect(openBtn.exists()).toBe(true);
    await openBtn.trigger("click");
    await flushPromises();

    expect(router.currentRoute.value.path).toBe("/library/101");
    expect(router.currentRoute.value.query).toMatchObject({
      version: "1011",
      view: "pdf",
      page: "2",
      bbox: "50,100,300,140",
    });
    drawer.unmount();
  });

  it("P1-1: strictly isolates PDF & reader versions — caching v1 and requesting v2 online/offline NEVER renders v1", async () => {
    trackTestUserId(302);
    const db = (await openUserDb(302))!;
    setupMockPdfDoc(3);

    const v1Doc = makePdfReaderDoc({
      id: 1011,
      version_no: 1,
      pdf_page_count: 3,
      pdf_preview_allowed: true,
    });
    const v2Doc = makePdfReaderDoc({
      id: 1012,
      version_no: 2,
      pdf_page_count: 3,
      pdf_preview_allowed: true,
    });
    const v1Bytes = new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31]);

    // Cache v1 reader + v1 PDF blob only
    await cacheReaderDocument(db, v1Doc);
    await saveOfflinePdfBlob(db, {
      doc_id: 101,
      version_id: 1011,
      scope: "personal",
      title: "计算机网络讲义 v1",
      data: v1Bytes,
    });

    // 1. Explicit versionId miss MUST return null (never fall back to v1)
    expect(await getOfflinePdfBlob(db, 101, 1012)).toBeNull();
    expect((await getOfflinePdfBlob(db, 101, 1011))?.version_id).toBe(1011);

    // 2. Online request for v2 MUST fetch network URL for v2 and MUST NOT pass v1 offline bytes
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/library/101?version=1012")) {
        return new Response(JSON.stringify(v2Doc), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 404 });
    });

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/library", component: { template: "<div />" } },
        { path: "/library/:docId", component: LibraryReaderPage },
      ],
    });
    await router.push("/library/101?version=1012&view=pdf");
    await router.isReady();

    const onlineWrap = mount(LibraryReaderPage, { global: { plugins: [router] } });
    const onlineDeadline = Date.now() + 3000;
    while (Date.now() < onlineDeadline && getDocumentMock.mock.calls.length === 0) {
      await flushPromises();
      await new Promise((r) => setTimeout(r, 10));
    }
    expect(getDocumentMock).toHaveBeenCalledTimes(1);
    const onlineCallArg = getDocumentMock.mock.calls[0][0] as Record<string, unknown>;
    expect(onlineCallArg.url).toBe("/api/v1/library/101/file?version=1012");
    expect(onlineCallArg.data).toBeUndefined();
    onlineWrap.unmount();

    // 3. Offline request for v2 when only v1 is cached MUST show uncached error and NEVER render v1
    getDocumentMock.mockClear();
    await cacheReaderDocument(db, v1Doc);
    setNavigatorOnline(false, false);

    const offlineWrap = mount(LibraryReaderPage, { global: { plugins: [router] } });
    const offlineDeadline = Date.now() + 3000;
    while (Date.now() < offlineDeadline && !offlineWrap.find('[role="alert"]').exists()) {
      await flushPromises();
      await new Promise((r) => setTimeout(r, 10));
    }
    expect(offlineWrap.find('[role="alert"]').text()).toContain("未离线缓存");
    expect(offlineWrap.find('[data-testid="pdf-viewer-canvas"]').exists()).toBe(false);
    expect(getDocumentMock).toHaveBeenCalledTimes(0);
    offlineWrap.unmount();

    // 4. PdfHighlightViewer direct guard rejects mismatched offlineDataVersionId
    const directGuard = mount(PdfHighlightViewer, {
      props: {
        docId: 101,
        versionId: 1012,
        fileUrl: "/api/v1/library/101/file?version=1012",
        offlineData: v1Bytes,
        offlineDataVersionId: 1011,
        offline: true,
      },
    });
    await flushPromises();
    expect(directGuard.find('[data-testid="pdf-offline-fallback"]').exists()).toBe(true);
    expect(getDocumentMock).toHaveBeenCalledTimes(0);
    directGuard.unmount();
  });

  it("P2-2: enforces true LRU eviction on offline_pdf_blobs by advancing cached_at on read hits", async () => {
    trackTestUserId(303);
    const db = (await openUserDb(303))!;
    const chunk20MiB = new Uint8Array(20 * 1024 * 1024);

    // Insert A (older) then B (newer), total 40 MiB <= 50 MiB
    await saveOfflinePdfBlob(db, {
      doc_id: 1,
      version_id: 11,
      scope: "personal",
      title: "Doc A",
      data: chunk20MiB,
      cached_at: "2026-11-30T01:00:00.000Z",
    });
    await saveOfflinePdfBlob(db, {
      doc_id: 2,
      version_id: 21,
      scope: "personal",
      title: "Doc B",
      data: chunk20MiB,
      cached_at: "2026-11-30T02:00:00.000Z",
    });

    // Reading A advances A's cached_at above B (making B the least recently used)
    const hitA = await getOfflinePdfBlob(db, 1, 11);
    expect(hitA).not.toBeNull();
    expect(hitA!.cached_at > "2026-11-30T02:00:00.000Z").toBe(true);

    // Insert C (20 MiB -> total 60 MiB > 50 MiB cap): MUST evict cold B and retain hot A + C
    await saveOfflinePdfBlob(db, {
      doc_id: 3,
      version_id: 31,
      scope: "personal",
      title: "Doc C",
      data: chunk20MiB,
    });

    expect(await getOfflinePdfBlob(db, 2, 21, { touchLru: false })).toBeNull();
    expect(await getOfflinePdfBlob(db, 1, 11, { touchLru: false })).not.toBeNull();
    expect(await getOfflinePdfBlob(db, 3, 31, { touchLru: false })).not.toBeNull();
  });
});
