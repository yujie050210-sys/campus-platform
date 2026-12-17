import { onBeforeUnmount, onMounted, ref } from "vue";

/**
 * 动效偏好（两条来源任一生效即为 true）：
 * - 系统 `prefers-reduced-motion: reduce`
 * - 本机 `html[data-motion="off"]`（外观设置写入，main.ts 在入口应用）
 *
 * 监听两者变化，供 JS 侧取消 rAF、移除指针监听与跳过一次性装饰。
 * 只在组件 setup 中调用（内部使用 onMounted / onBeforeUnmount）。
 */
export function useMotionPreference() {
  const reduced = ref(false);
  let media: MediaQueryList | null = null;
  let observer: MutationObserver | null = null;

  function sync() {
    if (typeof document === "undefined") return;
    reduced.value =
      Boolean(media?.matches) || document.documentElement.dataset.motion === "off";
  }

  onMounted(() => {
    if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
      media = window.matchMedia("(prefers-reduced-motion: reduce)");
      media.addEventListener?.("change", sync);
    }
    if (typeof MutationObserver !== "undefined") {
      observer = new MutationObserver(sync);
      observer.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["data-motion"],
      });
    }
    sync();
  });

  onBeforeUnmount(() => {
    media?.removeEventListener?.("change", sync);
    media = null;
    observer?.disconnect();
    observer = null;
  });

  return { reduced };
}
