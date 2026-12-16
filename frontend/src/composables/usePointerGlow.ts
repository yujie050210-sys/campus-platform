/**
 * 液态玻璃的指针高光。
 *
 * 把指针位置写到两个无子节点的叶子元素上：描边 `.app-window__rim` 的 --mx / --my，
 * 光斑 `.app-window__glow` 的 transform。rAF 节流，每帧最多写一次。
 *
 * 启用条件（pointer:fine、非 reduced-motion、未开「关闭透明效果」/「减弱动效」）是响应式的：
 * 监听根元素的 data-transparency / data-motion 与两条媒体查询，变化后立即生效，不必刷新页面。
 *
 * 壳层矩形只在 pointerenter 时量一次：规范 §9.5 不允许在 resize 回调里读
 * getBoundingClientRect，窗口尺寸变化后下一次进入壳层时自然会重新量。
 */
import { onBeforeUnmount, onMounted, type Ref } from "vue";

export function usePointerGlow(
  shell: Ref<HTMLElement | null>,
  rim: Ref<HTMLElement | null>,
  glow: Ref<HTMLElement | null>,
) {
  let raf = 0;
  let x = 0;
  let y = 0;
  let left = 0;
  let top = 0;
  let active = false;
  let observer: MutationObserver | null = null;

  const canQuery = typeof window !== "undefined" && typeof window.matchMedia === "function";
  const fine = canQuery ? window.matchMedia("(pointer: fine)") : null;
  const reduce = canQuery ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;

  function enabled(): boolean {
    if (!fine || !reduce) return false;
    const root = document.documentElement;
    if (root.dataset.transparency === "off" || root.dataset.motion === "off") return false;
    return fine.matches && !reduce.matches;
  }

  /** 条件变化后重新求值；关闭时立刻收掉光斑，不等指针离开。 */
  function sync() {
    const next = enabled();
    if (next === active) return;
    active = next;
    if (active) return;
    if (raf) {
      window.cancelAnimationFrame(raf);
      raf = 0;
    }
    shell.value?.classList.remove("has-pointer");
  }

  function measure() {
    const rect = shell.value?.getBoundingClientRect();
    if (!rect) return;
    left = rect.left;
    top = rect.top;
  }

  function paint() {
    raf = 0;
    const px = Math.round(x - left);
    const py = Math.round(y - top);
    rim.value?.style.setProperty("--mx", `${px}px`);
    rim.value?.style.setProperty("--my", `${py}px`);
    if (glow.value) glow.value.style.transform = `translate3d(${px}px, ${py}px, 0)`;
  }

  function onMove(event: PointerEvent) {
    if (!active || event.pointerType === "touch") return;
    x = event.clientX;
    y = event.clientY;
    if (!raf) raf = window.requestAnimationFrame(paint);
  }

  function onEnter(event: PointerEvent) {
    if (!active || event.pointerType === "touch") return;
    measure();
    shell.value?.classList.add("has-pointer");
    onMove(event);
  }

  function onLeave() {
    shell.value?.classList.remove("has-pointer");
  }

  onMounted(() => {
    const el = shell.value;
    if (!el) return;
    active = enabled();
    el.addEventListener("pointerenter", onEnter, { passive: true });
    el.addEventListener("pointermove", onMove, { passive: true });
    el.addEventListener("pointerleave", onLeave, { passive: true });
    if (typeof MutationObserver !== "undefined") {
      observer = new MutationObserver(sync);
      observer.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["data-transparency", "data-motion"],
      });
    }
    fine?.addEventListener?.("change", sync);
    reduce?.addEventListener?.("change", sync);
  });

  onBeforeUnmount(() => {
    const el = shell.value;
    if (raf) window.cancelAnimationFrame(raf);
    observer?.disconnect();
    observer = null;
    fine?.removeEventListener?.("change", sync);
    reduce?.removeEventListener?.("change", sync);
    if (!el) return;
    el.removeEventListener("pointerenter", onEnter);
    el.removeEventListener("pointermove", onMove);
    el.removeEventListener("pointerleave", onLeave);
  });
}
