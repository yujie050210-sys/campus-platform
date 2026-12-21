import { createApp } from "vue";
import { createPinia } from "pinia";
import ElementPlus from "element-plus";
import zhCn from "element-plus/es/locale/lang/zh-cn";
import "element-plus/dist/index.css";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/v4.css";
import "./styles/v3.css";
import "./styles/motion.css";
import "./styles/r10.css";
import "./styles/element.css";
import "./styles/campus.css";
import App from "./App.vue";
import { router } from "./router";
import { onCsrfRefreshed, onUnauthorized, onWorkspaceStale, setCsrf } from "./api/client";
import { isTauriRuntime, listenFocusAssistant } from "./api/desktop";
import { syncDesktopRemindersFromLocal } from "./desktop/reminders";
import { useAuth } from "./stores/auth";
import { usePreferences } from "./stores/preferences";
import { useTheme } from "./stores/theme";
import {
  attachNetworkListeners,
  getAuthSessionGen,
  installAuthFetchGuard,
} from "./offline/network";
import { createAppUnauthorizedHandler, setSyncCsrf, setSyncHooks } from "./offline/syncEngine";

// 入口处应用主题
useTheme();

const app = createApp(App);
const pinia = createPinia();
app.use(pinia);
app.use(router);
app.use(ElementPlus, { locale: zhCn });

// 开发期把渲染错误留在 window 上，便于 CDP 定位（生产不启用）
if (import.meta.env.DEV) {
  app.config.errorHandler = (error, _instance, info) => {
    (window as unknown as { __vueErr?: string }).__vueErr = `${String(error)} @ ${info}`;
    console.error(error, info);
  };
}

// 答辩保险：localStorage.setItem("motion", "off") 后全站关闭动效（默认不启用）。
// 对应 styles/motion.css 的 L2 静态降级。
if (localStorage.getItem("motion") === "off") {
  document.documentElement.dataset.motion = "off";
}

// 「关闭透明效果」：置为 off 后顶栏与 Today 的玻璃面板（计时片、周趋势）关闭 backdrop-filter 并退化为实底
// （tokens.css / v4.css / r10.css）。主卡亮色与静态立体几何不受影响。
if (localStorage.getItem("transparency") === "off") {
  document.documentElement.dataset.transparency = "off";
}

attachNetworkListeners();
installAuthFetchGuard();

if (isTauriRuntime()) {
  document.documentElement.classList.add("is-desktop-runtime");
  void listenFocusAssistant(() => {
    if (router.currentRoute.value.path !== "/assistant") {
      void router.push("/assistant");
    }
  });
  void useAuth().hydrateDesktopSession();
}

let lastPrefsRefreshMs = 0;

onCsrfRefreshed((token) => {
  setSyncCsrf(token);
});

onWorkspaceStale(() => {
  useAuth().handleWorkspaceStale();
});

setSyncHooks({
  onCsrfRefreshed: (token) => {
    setCsrf(token);
  },
  onDataChanged: () => {
    const nowMs = Date.now();
    if (nowMs - lastPrefsRefreshMs < 300) return;
    lastPrefsRefreshMs = nowMs;
    const auth = useAuth();
    if (auth.user) {
      const authGen = getAuthSessionGen();
      void usePreferences().refreshFromLocal({
        userId: auth.user.id,
        role: "student",
        authGen,
      });
      void syncDesktopRemindersFromLocal({
        userId: auth.user.id,
        authGen,
      });
    }
  },
  onAuthExpired: () => {
    useAuth().handleSessionExpired();
  },
  onWorkspaceStale: () => {
    useAuth().handleWorkspaceStale();
  },
});

onUnauthorized(
  createAppUnauthorizedHandler({
    onReset: () => {
      useAuth().handleSessionExpired();
    },
  }),
);

app.mount("#app");
