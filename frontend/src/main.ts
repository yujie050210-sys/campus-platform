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
import "./styles/element.css";
import App from "./App.vue";
import { router } from "./router";
import { onUnauthorized, setCsrf } from "./api/client";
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
import { createAppUnauthorizedHandler, setSyncHooks } from "./offline/syncEngine";

// 入口处应用主题：登录页在 AppShell 之外，不引用 theme store；
// 若等到 AppShell 才 apply，深色用户退出登录会看到一张亮色登录页。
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

attachNetworkListeners();
installAuthFetchGuard();

if (isTauriRuntime()) {
  document.documentElement.classList.add("is-desktop-runtime");
  // M4-A：非阻塞桌面启动初始化——监听 Alt+Space 呼出助手事件，并发起纯本地指纹水合
  void listenFocusAssistant(() => {
    if (router.currentRoute.value.path !== "/assistant") {
      void router.push("/assistant");
    }
  });
  void useAuth().hydrateDesktopSession();
}

let lastPrefsRefreshMs = 0;

setSyncHooks({
  onCsrfRefreshed: (token) => {
    setCsrf(token);
  },
  onDataChanged: () => {
    const nowMs = Date.now();
    if (nowMs - lastPrefsRefreshMs < 300) return;
    lastPrefsRefreshMs = nowMs;
    const auth = useAuth();
    if (auth.user?.role === "student") {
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
    const auth = useAuth();
    auth.reset({ clearDesktopCredential: true });
    if (router.currentRoute.value.meta.public) return;
    const current = router.currentRoute.value.fullPath;
    router.replace({
      path: "/login",
      query: {
        ...(current && current !== "/" ? { redirect: current } : {}),
        reason: "expired",
      },
    });
  },
});

onUnauthorized(
  createAppUnauthorizedHandler({
    onReset: () => {
      const auth = useAuth();
      auth.reset({ clearDesktopCredential: true });
    },
    onRedirect: () => {
      if (router.currentRoute.value.meta.public) return;
      const current = router.currentRoute.value.fullPath;
      router.replace({
        path: "/login",
        query: {
          ...(current && current !== "/" ? { redirect: current } : {}),
          reason: "expired",
        },
      });
    },
  }),
);

app.mount("#app");
