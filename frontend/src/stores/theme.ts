/**
 * 主题与界面密度：浅色 / 深色 / 跟随系统；标准 / 紧凑。
 * 只切换 <html data-theme> 与 <html data-density>，颜色与间距全部由 CSS 变量接管。
 */
import { computed, ref } from "vue";

export type ThemeMode = "light" | "dark" | "system";
export type UiDensity = "comfortable" | "compact";

const STORAGE_KEY = "campus.theme";
const DENSITY_STORAGE_KEY = "campus.density";

const storedRaw = typeof localStorage !== "undefined" ? localStorage.getItem(STORAGE_KEY) : null;
/** 登录页默认亮色：没有本地偏好时不再跟随系统，避免深色系统下首次进入就是暗色。 */
const stored: ThemeMode =
  storedRaw === "light" || storedRaw === "dark" || storedRaw === "system" ? storedRaw : "light";
if (!storedRaw && typeof localStorage !== "undefined") {
  localStorage.setItem(STORAGE_KEY, "light");
}

const storedDensityRaw =
  typeof localStorage !== "undefined" ? localStorage.getItem(DENSITY_STORAGE_KEY) : null;
const storedDensity: UiDensity = storedDensityRaw === "compact" ? "compact" : "comfortable";
if (!storedDensityRaw && typeof localStorage !== "undefined") {
  localStorage.setItem(DENSITY_STORAGE_KEY, "comfortable");
}

const mode = ref<ThemeMode>(stored);
const density = ref<UiDensity>(storedDensity);
const media =
  typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-color-scheme: dark)")
    : null;
const systemDark = ref(Boolean(media?.matches));

media?.addEventListener?.("change", (event) => {
  systemDark.value = event.matches;
  if (mode.value === "system") apply();
});

const resolved = computed<"light" | "dark">(() => {
  if (mode.value === "system") return systemDark.value ? "dark" : "light";
  return mode.value;
});

function apply(): void {
  if (typeof document === "undefined") return;
  document.documentElement.dataset.theme = resolved.value;
  document.documentElement.style.colorScheme = resolved.value;
}

function applyDensity(): void {
  if (typeof document === "undefined") return;
  document.documentElement.dataset.density = density.value;
}

export function setTheme(next: ThemeMode): void {
  mode.value = next;
  if (typeof localStorage !== "undefined") {
    localStorage.setItem(STORAGE_KEY, next);
  }
  apply();
}

export function setDensity(next: UiDensity): void {
  density.value = next;
  if (typeof localStorage !== "undefined") {
    localStorage.setItem(DENSITY_STORAGE_KEY, next);
  }
  applyDensity();
}

export function applyAppearance(themeMode?: ThemeMode, uiDensity?: UiDensity): void {
  if (themeMode === "light" || themeMode === "dark" || themeMode === "system") {
    setTheme(themeMode);
  }
  if (uiDensity === "comfortable" || uiDensity === "compact") {
    setDensity(uiDensity);
  }
}

export function toggleTheme(): ThemeMode {
  setTheme(resolved.value === "dark" ? "light" : "dark");
  return resolved.value;
}

export function useTheme() {
  if (typeof document !== "undefined") {
    if (!document.documentElement.dataset.theme) apply();
    if (!document.documentElement.dataset.density) applyDensity();
  }
  return { mode, resolved, density, setTheme, toggleTheme, setDensity, applyAppearance };
}

// 模块加载即应用主题与密度：登录页在 AppShell 之外，不调用 useTheme()，
// 否则用户选了深色/紧凑、退出登录后会看到一张默认外观的登录页。
apply();
applyDensity();
