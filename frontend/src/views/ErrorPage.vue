<script setup lang="ts">
import { useRouter } from "vue-router";
import { useAuth } from "../stores/auth";

const props = defineProps<{ code?: string }>();
const router = useRouter();
const auth = useAuth();

const isForbidden = props.code === "403";

function back() {
  router.replace(auth.user ? (auth.isAdmin ? "/admin/overview" : "/today") : "/login");
}
</script>

<template>
  <div class="error-page">
    <div class="error-card">
      <p class="code">{{ isForbidden ? "403" : "404" }}</p>
      <h1>{{ isForbidden ? "你没有权限查看此内容" : "该页面不存在" }}</h1>
      <p class="desc">
        {{ isForbidden ? "前端只影响导航体验，真正的权限由服务端判定。请使用合适角色的账号登录。" : "链接可能已经失效，或记录已被移除。" }}
      </p>
      <button class="btn btn-primary" type="button" @click="back">返回可访问的首页</button>
    </div>
  </div>
</template>

<style scoped>
.error-page {
  min-height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 40px 24px;
  text-align: center;
}

.error-card {
  width: 100%;
  max-width: 460px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 36px 32px 32px;
  border-radius: var(--v4-radius-panel);
  border: 1px solid var(--v4-glass-stroke);
  background:
    radial-gradient(180% 140% at 0% 0%, var(--error-sheen) 0%, var(--error-mid) 55%, var(--error-end) 100%);
  box-shadow: var(--v4-shadow-panel);
  --error-sheen: rgba(255, 255, 255, 0.74);
  --error-mid: rgba(255, 255, 255, 0.28);
  --error-end: rgba(255, 255, 255, 0.16);
}

:root[data-theme="dark"] .error-card {
  --error-sheen: rgba(255, 255, 255, 0.10);
  --error-mid: rgba(255, 255, 255, 0.04);
  --error-end: rgba(255, 255, 255, 0.02);
}

.code {
  font-family: var(--font-display);
  font-size: 64px;
  font-weight: 700;
  letter-spacing: -1.5px;
  color: var(--v4-accent);
  opacity: 0.24;
  line-height: 1;
}

h1 {
  font-family: var(--font-display);
  font-size: 21px;
  font-weight: 600;
  letter-spacing: -0.2px;
  color: var(--v4-ink);
}

.desc {
  font-size: 11.5px;
  color: var(--color-muted);
  max-width: 360px;
  line-height: 1.75;
}
</style>
