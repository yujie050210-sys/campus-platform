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
import { onUnauthorized } from "./api/client";
import { useAuth } from "./stores/auth";
import { useTheme } from "./stores/theme";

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

onUnauthorized(() => {
  const auth = useAuth();
  auth.reset();
  if (router.currentRoute.value.meta.public) return;
  const current = router.currentRoute.value.fullPath;
  router.replace({ path: "/login", query: current && current !== "/" ? { redirect: current } : {} });
});

app.mount("#app");
