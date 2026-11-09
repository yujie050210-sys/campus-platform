/**
 * 磁性主行动（P2，仅 Focus 页「开始专注」）
 * 限幅：位移 ≤4px、lerp 0.16、只在 hover:hover + pointer:fine + ≥1024px 生效，
 * prefers-reduced-motion 下完全关闭（不引任何依赖，纯 rAF + PointerEvent）。
 */
import { onBeforeUnmount, ref, type CSSProperties } from "vue";

const STRENGTH = 0.16;
const MAX = 4;
const LERP = 0.16;

export function useMagnetic() {
  const offset = ref({ x: 0, y: 0 });
  const style = ref<CSSProperties>({});
  let target = { x: 0, y: 0 };
  let raf = 0;

  function enabled() {
    if (typeof window === "undefined") return false;
    return (
      window.matchMedia("(hover: hover) and (pointer: fine) and (min-width: 1024px)").matches &&
      !window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  }

  function paint() {
    const x = Math.round(offset.value.x * 100) / 100;
    const y = Math.round(offset.value.y * 100) / 100;
    // 归零时清掉 inline transform，:active 的按压缩放才能生效
    style.value = Math.abs(x) < 0.05 && Math.abs(y) < 0.05 ? {} : { transform: `translate3d(${x}px, ${y}px, 0)` };
  }

  function loop() {
    raf = window.requestAnimationFrame(() => {
      offset.value = {
        x: offset.value.x + (target.x - offset.value.x) * LERP,
        y: offset.value.y + (target.y - offset.value.y) * LERP,
      };
      paint();
      if (Math.abs(target.x - offset.value.x) > 0.1 || Math.abs(target.y - offset.value.y) > 0.1) {
        loop();
      } else {
        raf = 0;
        offset.value = { ...target };
        paint();
      }
    });
  }

  function onPointermove(event: PointerEvent) {
    if (!enabled()) return;
    const el = event.currentTarget as HTMLElement;
    const rect = el.getBoundingClientRect();
    target = {
      x: Math.max(-MAX, Math.min(MAX, (event.clientX - rect.left - rect.width / 2) * STRENGTH)),
      y: Math.max(-MAX, Math.min(MAX, (event.clientY - rect.top - rect.height / 2) * STRENGTH)),
    };
    if (!raf) loop();
  }

  function onPointerleave() {
    target = { x: 0, y: 0 };
    if (!raf) loop();
  }

  onBeforeUnmount(() => {
    if (raf) window.cancelAnimationFrame(raf);
  });

  return { style, onPointermove, onPointerleave };
}
