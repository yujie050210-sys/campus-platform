import { defineStore } from "pinia";
import { api, setCsrf } from "../api/client";
import type { MeResponse, User } from "../api/types";

export const useAuth = defineStore("auth", {
  state: () => ({
    user: null as User | null,
    demoMode: true,
    provider: "mock",
    appName: "校园知识服务平台",
    school: "重庆文理学院",
    ready: false,
    loading: false,
    error: "",
  }),
  getters: {
    isAdmin: (state) => state.user?.role === "admin",
    isStudent: (state) => state.user?.role === "student",
    initials: (state) => (state.user?.display_name || "同学").slice(0, 1),
  },
  actions: {
    async login(username: string, password: string) {
      this.loading = true;
      this.error = "";
      try {
        const data = await api<MeResponse>("/auth/login", { method: "POST", body: { username, password } });
        setCsrf(data.csrf_token);
        this.user = data.user;
        this.demoMode = data.demo_mode;
        this.provider = data.model_provider;
        this.ready = true;
      } catch (error) {
        this.error = (error as Error).message;
        throw error;
      } finally {
        this.loading = false;
      }
    },
    async fetchMe() {
      try {
        const data = await api<MeResponse>("/auth/me");
        setCsrf(data.csrf_token);
        this.user = data.user;
        this.demoMode = data.demo_mode;
        this.provider = data.model_provider;
        this.appName = data.app_name;
        this.school = data.school;
      } catch {
        this.user = null;
      } finally {
        this.ready = true;
      }
    },
    async logout() {
      try {
        await api("/auth/logout", { method: "POST" });
      } catch {
        /* 会话已失效也继续清理本地状态 */
      }
      this.reset();
    },
    reset() {
      this.user = null;
      setCsrf("");
    },
  },
});
