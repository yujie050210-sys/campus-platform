/**
 * 主题：浅色 / 深色 / 跟随系统。
 * 只切换 <html data-theme>，颜色全部由 tokens.css 的变量接管，组件不用改。
 */
import { computed, ref } from "vue";

export type ThemeMode = "light" | "dark" | "system";

const STORAGE_KEY = "campus.theme";

const storedRaw = localStorage.getItem(STORAGE_KEY);
/** 登录页默认亮色：没有本地偏好时不再跟随系统，避免深色系统下首次进入就是暗色。 */
const stored: ThemeMode =
  storedRaw === "light" || storedRaw === "dark" || storedRaw === "system" ? storedRaw : "light";
if (!storedRaw) localStorage.setItem(STORAGE_KEY, "light");
const mode = ref<ThemeMode>(stored);
const media = window.matchMedia("(prefers-color-scheme: dark)");
const systemDark = ref(media.matches);

media.addEventListener("change", (event) => {
  systemDark.value = event.matches;
  if (mode.value === "system") apply();
});

const resolved = computed<"light" | "dark">(() => {
  if (mode.value === "system") return systemDark.value ? "dark" : "light";
  return mode.value;
});

function apply(): void {
  document.documentElement.dataset.theme = resolved.value;
  document.documentElement.style.colorScheme = resolved.value;
}

export function setTheme(next: ThemeMode): void {
  mode.value = next;
  localStorage.setItem(STORAGE_KEY, next);
  apply();
}

export function toggleTheme(): ThemeMode {
  setTheme(resolved.value === "dark" ? "light" : "dark");
  return resolved.value;
}

export function useTheme() {
  if (!document.documentElement.dataset.theme) apply();
  return { mode, resolved, setTheme, toggleTheme };
}

// 模块加载即应用主题：登录页在 AppShell 之外，不调用 useTheme()，
// 否则用户选了深色、退出登录后会看到一张亮色登录页。
apply();
