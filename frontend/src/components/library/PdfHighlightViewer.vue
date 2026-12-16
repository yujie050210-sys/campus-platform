<script lang="ts">
export const MAX_PDF_PAGES = 500;
export const PDF_PAGE_RENDER_TIMEOUT_MS = 15_000;

export interface PdfViewportLike {
  width: number;
  height: number;
  viewBox?: number[];
  convertToViewportRectangle: (rect: [number, number, number, number]) => number[];
}

export interface OverlayRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

/**
 * 将 pdfplumber 顶部原点坐标 [x0, top, x1, bottom] 映射至 PDF.js 视口 CSS 像素矩形。
 * 完整支持 0°/90°/180°/270° 旋转与 CropBox 偏移；对畸形/NaN/反转/越界 bbox 温和降级返回 null（仅滚页不高亮）。
 */
export function computeBboxOverlayRect(
  bbox: [number, number, number, number] | null | undefined,
  pageWidth: number | null | undefined,
  pageHeight: number | null | undefined,
  viewport: PdfViewportLike,
): OverlayRect | null {
  if (!bbox || !Array.isArray(bbox) || bbox.length !== 4) return null;
  const [x0, top, x1, bottom] = bbox;
  if (
    !Number.isFinite(x0) ||
    !Number.isFinite(top) ||
    !Number.isFinite(x1) ||
    !Number.isFinite(bottom)
  ) {
    return null;
  }
  if (x1 <= x0 || bottom <= top) {
    return null;
  }

  const vb =
    Array.isArray(viewport.viewBox) && viewport.viewBox.length === 4
      ? viewport.viewBox
      : [0, 0, pageWidth || viewport.width, pageHeight || viewport.height];
  const [vbX0, vbY0, vbX1, vbY1] = vb;
  const vbWidth = vbX1 - vbX0;
  const vbHeight = vbY1 - vbY0;
  if (!(vbWidth > 0) || !(vbHeight > 0)) return null;

  const refW =
    typeof pageWidth === "number" && Number.isFinite(pageWidth) && pageWidth > 0
      ? pageWidth
      : vbWidth;
  const refH =
    typeof pageHeight === "number" && Number.isFinite(pageHeight) && pageHeight > 0
      ? pageHeight
      : vbHeight;

  const eps = 1.0;
  if (x0 < -eps || top < -eps || x1 > refW + eps || bottom > refH + eps) {
    return null;
  }

  const sx = vbWidth / refW;
  const sy = vbHeight / refH;
  const pdfX0 = vbX0 + x0 * sx;
  const pdfX1 = vbX0 + x1 * sx;
  const pdfYTop = vbY1 - top * sy;
  const pdfYBottom = vbY1 - bottom * sy;

  const rect = viewport.convertToViewportRectangle([pdfX0, pdfYBottom, pdfX1, pdfYTop]);
  if (!Array.isArray(rect) || rect.length !== 4 || rect.some((v) => !Number.isFinite(v))) {
    return null;
  }

  const left = Math.min(rect[0], rect[2]);
  const topPx = Math.min(rect[1], rect[3]);
  const width = Math.abs(rect[2] - rect[0]);
  const height = Math.abs(rect[3] - rect[1]);
  if (!(width > 0) || !(height > 0)) return null;
  if (left + width < 0 || topPx + height < 0 || left > viewport.width + 2 || topPx > viewport.height + 2) {
    return null;
  }

  return {
    left: Math.max(0, left),
    top: Math.max(0, topPx),
    width: Math.min(width, Math.max(0, viewport.width - Math.max(0, left))),
    height: Math.min(height, Math.max(0, viewport.height - Math.max(0, topPx))),
  };
}
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import * as pdfjsLib from "pdfjs-dist";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import {
  isDesktopTransportActive,
  triggerUnauthorized,
} from "../../api/client";

if (pdfjsLib.GlobalWorkerOptions) {
  pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;
}

const props = withDefaults(
  defineProps<{
    docId: number;
    versionId: number | null;
    fileUrl: string;
    offlineData?: ArrayBuffer | Uint8Array | null;
    /** P1-1：离线 Blob 所属版本 ID；传入时必须与 versionId 严格一致，严禁跨版渲染。 */
    offlineDataVersionId?: number | null;
    initialPage?: number | null;
    highlightBbox?: [number, number, number, number] | null;
    highlightPageWidth?: number | null;
    highlightPageHeight?: number | null;
    offline?: boolean;
    renderTimeoutMs?: number;
  }>(),
  {
    offlineData: null,
    offlineDataVersionId: undefined,
    initialPage: 1,
    highlightBbox: null,
    highlightPageWidth: null,
    highlightPageHeight: null,
    offline: false,
    renderTimeoutMs: PDF_PAGE_RENDER_TIMEOUT_MS,
  },
);

const emit = defineEmits<{
  (e: "fallback-chunks", reason: string): void;
  (e: "page-change", page: number): void;
  (e: "loaded", info: { numPages: number; source: "offline" | "network" }): void;
}>();

const canvasRef = ref<HTMLCanvasElement | null>(null);
const loading = ref(false);
const rendering = ref(false);
const errorText = ref("");
const sourceMode = ref<"offline" | "network" | "none">("none");
const totalPages = ref(0);
const currentPage = ref(Math.max(1, props.initialPage || 1));
const scale = ref(1.2);
const rotation = ref(0);
const canvasSize = ref({ width: 0, height: 0 });
const highlightOverlay = ref<OverlayRect | null>(null);
const bboxDegraded = ref(false);

let activeLoadingTask: { promise: Promise<any>; destroy?: () => Promise<void> | void } | null = null;
let activePdfDoc: { numPages: number; getPage: (n: number) => Promise<any>; destroy?: () => Promise<void> | void } | null = null;
let activeRenderTask: { promise: Promise<void>; cancel?: () => void } | null = null;
let activeAbortController: AbortController | null = null;
let loadGeneration = 0;
let renderGeneration = 0;
let disposed = false;

/** P1-1：仅在 offlineData 校验与当前 versionId 一致（或未声明版本绑定）时方可使用离线字节流。 */
const verifiedOfflineData = computed<ArrayBuffer | Uint8Array | null>(() => {
  if (!props.offlineData) return null;
  if (props.offlineDataVersionId !== undefined) {
    if (props.versionId == null || props.offlineDataVersionId !== props.versionId) {
      return null;
    }
  }
  return props.offlineData;
});

const isOfflineWithoutBlob = computed(() => Boolean(props.offline && !verifiedOfflineData.value));

const overlayStyle = computed(() => {
  if (!highlightOverlay.value) return {};
  return {
    left: `${highlightOverlay.value.left}px`,
    top: `${highlightOverlay.value.top}px`,
    width: `${highlightOverlay.value.width}px`,
    height: `${highlightOverlay.value.height}px`,
  };
});

function cancelActiveRender() {
  renderGeneration += 1;
  if (activeRenderTask) {
    try {
      activeRenderTask.cancel?.();
    } catch {
      /* ignore cancel errors */
    }
    activeRenderTask = null;
  }
}

async function destroyActiveDocument() {
  loadGeneration += 1;
  cancelActiveRender();
  if (activeAbortController) {
    try {
      activeAbortController.abort();
    } catch {
      /* ignore */
    }
    activeAbortController = null;
  }
  const doc = activePdfDoc;
  activePdfDoc = null;
  const task = activeLoadingTask;
  activeLoadingTask = null;

  if (doc) {
    try {
      await doc.destroy?.();
    } catch {
      /* ignore */
    }
  }
  if (task) {
    try {
      await task.destroy?.();
    } catch {
      /* ignore */
    }
  }
}

async function prefetchAdjacentPages(pdfDoc: any, centerPage: number, gen: number) {
  // 仅懒加载当前页 ±1 的页对象，严禁全量并发解码
  const neighbors = [centerPage - 1, centerPage + 1].filter(
    (p) => p >= 1 && p <= pdfDoc.numPages,
  );
  for (const p of neighbors) {
    if (disposed || gen !== renderGeneration || activePdfDoc !== pdfDoc) return;
    try {
      await pdfDoc.getPage(p);
    } catch {
      /* best-effort prefetch */
    }
  }
}

async function renderCurrentPage() {
  const pdfDoc = activePdfDoc;
  const canvas = canvasRef.value;
  if (!pdfDoc || !canvas || disposed) return;

  cancelActiveRender();
  const myRenderGen = renderGeneration;
  rendering.value = true;
  errorText.value = "";
  highlightOverlay.value = null;
  bboxDegraded.value = false;

  const targetPage = Math.max(1, Math.min(currentPage.value, pdfDoc.numPages));
  if (targetPage !== currentPage.value) {
    currentPage.value = targetPage;
  }

  let timeoutHandle: ReturnType<typeof setTimeout> | null = null;
  try {
    const page = await pdfDoc.getPage(targetPage);
    if (disposed || myRenderGen !== renderGeneration) return;

    const effectiveRotation = ((page.rotate || 0) + rotation.value) % 360;
    const viewport = page.getViewport({ scale: scale.value, rotation: effectiveRotation });
    canvas.width = Math.max(1, Math.floor(viewport.width));
    canvas.height = Math.max(1, Math.floor(viewport.height));
    canvasSize.value = { width: viewport.width, height: viewport.height };

    const ctx = canvas.getContext("2d");
    if (!ctx) {
      errorText.value = "当前浏览器不支持 Canvas 2D 渲染，请切换切片视图。";
      return;
    }

    // D10 安全基线：强制禁用批注/脚本/XFA 层，严禁实例化 AnnotationLayer / PDFScriptingManager
    const renderTask = page.render({
      canvasContext: ctx,
      viewport,
      annotationMode: pdfjsLib.AnnotationMode?.DISABLE ?? 0,
    });
    activeRenderTask = renderTask;

    const timeoutPromise = new Promise<never>((_, reject) => {
      timeoutHandle = setTimeout(() => {
        try {
          renderTask.cancel?.();
        } catch {
          /* ignore */
        }
        reject(new Error("PDF_RENDER_TIMEOUT"));
      }, props.renderTimeoutMs);
    });

    await Promise.race([renderTask.promise, timeoutPromise]);
    if (disposed || myRenderGen !== renderGeneration) return;

    if (props.highlightBbox && (!props.initialPage || props.initialPage === targetPage)) {
      const rect = computeBboxOverlayRect(
        props.highlightBbox,
        props.highlightPageWidth,
        props.highlightPageHeight,
        viewport,
      );
      if (rect) {
        highlightOverlay.value = rect;
      } else {
        bboxDegraded.value = true;
      }
    }

    void prefetchAdjacentPages(pdfDoc, targetPage, myRenderGen);
  } catch (err) {
    if (disposed || myRenderGen !== renderGeneration) return;
    const msg = err instanceof Error ? err.message : String(err);
    if (msg.includes("RenderingCancelled") || msg.includes("cancel")) {
      return;
    }
    if (msg === "PDF_RENDER_TIMEOUT") {
      errorText.value = "该页渲染超过 15 秒超时限制，已自动中止；可切换切片视图继续阅读。";
    } else {
      errorText.value = "PDF 页面渲染失败，已保留切片视图降级通道。";
    }
  } finally {
    if (timeoutHandle) clearTimeout(timeoutHandle);
    if (myRenderGen === renderGeneration) {
      activeRenderTask = null;
      rendering.value = false;
    }
  }
}

async function loadDocument() {
  highlightOverlay.value = null;
  bboxDegraded.value = false;
  errorText.value = "";
  totalPages.value = 0;

  await destroyActiveDocument();
  if (disposed) return;

  if (isOfflineWithoutBlob.value) {
    sourceMode.value = "none";
    loading.value = false;
    return;
  }

  const myLoadGen = ++loadGeneration;
  loading.value = true;
  activeAbortController = typeof AbortController !== "undefined" ? new AbortController() : null;

  try {
    const desktop = isDesktopTransportActive();

    // D10 硬编码安全配置：禁用 eval / XFA / OffscreenCanvas，开启 Range 流式读取；
    // Golf §2：首版原生桥关闭，JS 不注入明文 Bearer，Web 保持 withCredentials: true。
    const sourceParams: Record<string, unknown> = {
      isEvalSupported: false,
      enableXfa: false,
      isOffscreenCanvasSupported: false,
      disableAutoFetch: false,
      disableStream: false,
      disableRange: false,
      withCredentials: !desktop,
    };

    const offlineBytes = verifiedOfflineData.value;
    if (offlineBytes) {
      sourceMode.value = "offline";
      sourceParams.data =
        offlineBytes instanceof Uint8Array
          ? new Uint8Array(offlineBytes)
          : new Uint8Array(offlineBytes.slice(0));
    } else {
      sourceMode.value = "network";
      sourceParams.url = props.fileUrl;
    }

    const loadingTask = pdfjsLib.getDocument(sourceParams as any);
    activeLoadingTask = loadingTask;
    const pdfDoc = await loadingTask.promise;

    if (disposed || myLoadGen !== loadGeneration) {
      try {
        await pdfDoc?.destroy?.();
      } catch {
        /* ignore */
      }
      return;
    }

    // 纵深防御：即使服务端预检后仍二次核验页数上限 <= 500
    if (pdfDoc.numPages > MAX_PDF_PAGES) {
      await destroyActiveDocument();
      emit("fallback-chunks", `PDF 共 ${pdfDoc.numPages} 页，超过 ${MAX_PDF_PAGES} 页上限，已切换切片视图`);
      return;
    }

    activePdfDoc = pdfDoc;
    totalPages.value = pdfDoc.numPages;
    const target = Math.max(1, Math.min(props.initialPage || 1, pdfDoc.numPages));
    currentPage.value = target;
    emit("loaded", {
      numPages: pdfDoc.numPages,
      source: sourceMode.value === "offline" ? "offline" : "network",
    });
    await renderCurrentPage();
  } catch (err) {
    if (disposed || myLoadGen !== loadGeneration) return;
    const status = (err as { status?: number })?.status;
    const errMsg = err instanceof Error ? err.message : "";
    if (isDesktopTransportActive() && (status === 401 || /\b401\b/.test(errMsg))) {
      triggerUnauthorized();
    }
    errorText.value =
      err instanceof Error && err.message
        ? `PDF 原件加载失败（${err.message}），可切换切片视图阅读。`
        : "PDF 原件加载失败，可切换切片视图阅读。";
  } finally {
    if (myLoadGen === loadGeneration) {
      loading.value = false;
    }
  }
}

function goPage(nextPage: number) {
  if (!activePdfDoc) return;
  const clamped = Math.max(1, Math.min(Math.floor(nextPage), totalPages.value || 1));
  if (clamped === currentPage.value) return;
  currentPage.value = clamped;
  emit("page-change", clamped);
  void renderCurrentPage();
}

function zoom(delta: number) {
  scale.value = Math.max(0.6, Math.min(2.4, Number((scale.value + delta).toFixed(2))));
  void renderCurrentPage();
}

function rotateCw() {
  rotation.value = (rotation.value + 90) % 360;
  void renderCurrentPage();
}

watch(
  () => [
    props.docId,
    props.versionId,
    props.fileUrl,
    props.offlineData,
    props.offlineDataVersionId,
    props.offline,
  ],
  () => {
    highlightOverlay.value = null;
    void loadDocument();
  },
);

watch(
  () => [props.initialPage, props.highlightBbox, props.highlightPageWidth, props.highlightPageHeight],
  () => {
    if (!activePdfDoc) return;
    const next = Math.max(1, Math.min(props.initialPage || 1, totalPages.value || 1));
    currentPage.value = next;
    void renderCurrentPage();
  },
  { deep: true },
);

onMounted(() => {
  void loadDocument();
});

onBeforeUnmount(() => {
  disposed = true;
  void destroyActiveDocument();
});
</script>

<template>
  <section class="pdf-viewer" aria-label="PDF 原件阅读器">
    <div v-if="isOfflineWithoutBlob" class="pdf-viewer__fallback" data-testid="pdf-offline-fallback">
      <div>
        <strong>当前处于离线模式，且尚未缓存该 PDF 原件</strong>
        <p>可切换回“解析切片”阅读本地已缓存的文本内容，或在联网后点击“保存离线 PDF”。</p>
      </div>
      <button
        type="button"
        class="btn btn-quiet btn-sm"
        @click="emit('fallback-chunks', '离线模式未缓存 PDF 原件')"
      >
        切换切片视图
      </button>
    </div>

    <template v-else>
      <header class="pdf-viewer__toolbar">
        <div class="pdf-viewer__nav">
          <button
            type="button"
            class="btn btn-quiet btn-sm"
            :disabled="currentPage <= 1 || loading"
            @click="goPage(currentPage - 1)"
          >
            上一页
          </button>
          <span class="pdf-viewer__page-ind" data-testid="pdf-page-indicator">
            {{ totalPages > 0 ? `${currentPage} / ${totalPages}` : "0 / 0" }}
          </span>
          <button
            type="button"
            class="btn btn-quiet btn-sm"
            :disabled="currentPage >= totalPages || loading"
            @click="goPage(currentPage + 1)"
          >
            下一页
          </button>
        </div>

        <div class="pdf-viewer__controls">
          <span v-if="sourceMode === 'offline'" class="pdf-viewer__badge">离线缓存原件</span>
          <button type="button" class="btn btn-quiet btn-sm" :disabled="loading" @click="zoom(-0.2)">-</button>
          <span class="pdf-viewer__scale">{{ Math.round(scale * 100) }}%</span>
          <button type="button" class="btn btn-quiet btn-sm" :disabled="loading" @click="zoom(0.2)">+</button>
          <button type="button" class="btn btn-quiet btn-sm" :disabled="loading" @click="rotateCw">
            旋转 90°
          </button>
        </div>
      </header>

      <div v-if="bboxDegraded" class="pdf-viewer__notice">
        已定位到第 {{ currentPage }} 页；原引用区域坐标超出当前页范围，未叠加高亮框。
      </div>

      <div v-if="errorText" class="pdf-viewer__error">
        <span>{{ errorText }}</span>
        <button
          type="button"
          class="btn btn-quiet btn-sm"
          @click="emit('fallback-chunks', errorText)"
        >
          返回切片视图
        </button>
      </div>

      <div class="pdf-viewer__stage">
        <div
          class="pdf-viewer__canvas-wrap"
          :style="canvasSize.width ? { width: `${canvasSize.width}px`, height: `${canvasSize.height}px` } : {}"
        >
          <canvas ref="canvasRef" class="pdf-viewer__canvas" data-testid="pdf-viewer-canvas" />
          <div
            v-if="highlightOverlay"
            class="pdf-viewer__bbox"
            data-testid="pdf-bbox-highlight"
            :style="overlayStyle"
            aria-label="引用定位高亮区域"
          />
        </div>
        <div v-if="loading || rendering" class="pdf-viewer__loading">正在安全渲染 PDF 页面…</div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.pdf-viewer {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.pdf-viewer__toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--r-lg);
  background: var(--card);
  box-shadow: var(--shadow), inset 0 0 0 1px var(--card-edge), inset 0 1px 0 var(--card-line);
}

.pdf-viewer__nav,
.pdf-viewer__controls {
  display: flex;
  align-items: center;
  gap: 8px;
}

.pdf-viewer__page-ind,
.pdf-viewer__scale {
  font-family: var(--num);
  font-size: 12.5px;
  color: var(--ink-2);
  font-variant-numeric: tabular-nums;
  min-width: 56px;
  text-align: center;
}

.pdf-viewer__badge {
  font-size: 11.5px;
  padding: 2px 9px;
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--good) 14%, transparent);
  color: var(--good);
  white-space: nowrap;
}

.pdf-viewer__notice {
  font-size: 12.5px;
  line-height: 1.6;
  padding: 10px 14px;
  border-radius: var(--r-sm);
  background: var(--color-warning-bg);
  color: var(--color-warning);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--warn) 30%, transparent);
}

.pdf-viewer__error,
.pdf-viewer__fallback {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px;
  border-radius: var(--r-md);
  background: var(--color-warning-bg);
  color: var(--color-warning);
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--warn) 30%, transparent);
  font-size: 13px;
  line-height: 1.6;
}

.pdf-viewer__fallback p {
  margin: 4px 0 0;
  font-size: 12.5px;
}

.pdf-viewer__stage {
  position: relative;
  overflow: auto;
  padding: 16px;
  border-radius: var(--r-lg);
  background: var(--well);
  box-shadow: inset 0 0 0 1px var(--well-line);
  min-height: 360px;
  display: flex;
  justify-content: center;
  align-items: flex-start;
}

.pdf-viewer__canvas-wrap {
  position: relative;
  /* 纸面固定为白色：PDF 画布本身不透明，页面在暗色主题下也保持白纸。 */
  background: #fff;
  box-shadow: var(--shadow);
}

.pdf-viewer__canvas {
  display: block;
}

/* 引用定位高亮：功能色（琥珀），几何由内联 style 决定，这里只管颜色。 */
.pdf-viewer__bbox {
  position: absolute;
  pointer-events: none;
  border: 2px solid var(--warn);
  background: color-mix(in srgb, var(--warn) 28%, transparent);
  border-radius: 3px;
  box-sizing: border-box;
}

.pdf-viewer__loading {
  position: absolute;
  top: 16px;
  right: 16px;
  font-size: 12px;
  padding: 4px 10px;
  border-radius: var(--r-pill);
  background: var(--focus-card-bg);
  color: var(--on-dark);
  box-shadow: var(--shadow);
}
</style>
