import { defineStore } from "pinia";
import { api } from "../api/client";
import type { FocusSession } from "../api/types";

export const useFocus = defineStore("focus", {
  state: () => ({
    session: null as FocusSession | null,
    fetchedAt: 0,
    tick: 0,
    loading: false,
    offline: false,
    timer: 0 as number | ReturnType<typeof setInterval>,
  }),
  getters: {
    isActive: (state) => state.session?.status === "running" || state.session?.status === "paused",
    remainingSeconds(): number {
      if (!this.session) return 0;
      if (this.session.status !== "running") return this.session.remaining_seconds;
      const elapsed = (Date.now() - this.fetchedAt) / 1000;
      // tick 依赖：让 getter 随秒刷新
      void this.tick;
      return Math.max(0, Math.round(this.session.remaining_seconds - elapsed));
    },
    elapsedLabel(): string {
      const total = Math.max(0, (this.session?.target_minutes || 0) * 60 - this.remainingSeconds);
      const minutes = Math.floor(total / 60);
      const seconds = total % 60;
      return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
    },
    remainingLabel(): string {
      const minutes = Math.floor(this.remainingSeconds / 60);
      const seconds = this.remainingSeconds % 60;
      return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
    },
  },
  actions: {
    apply(session: FocusSession | null) {
      this.session = session;
      this.fetchedAt = Date.now();
    },
    async refresh() {
      try {
        const data = await api<{ session: FocusSession | null }>("/focus/sessions/current");
        this.apply(data.session);
        this.offline = false;
      } catch {
        this.offline = true;
      }
    },
    startTicking() {
      if (this.timer) return;
      this.timer = setInterval(() => {
        this.tick += 1;
      }, 1000);
    },
    stopTicking() {
      if (this.timer) {
        clearInterval(this.timer as ReturnType<typeof setInterval>);
        this.timer = 0;
      }
    },
    async start(duration: number, taskId: number | null, key: string) {
      const data = await api<FocusSession>("/focus/sessions", {
        method: "POST",
        body: { duration_minutes: duration, task_id: taskId },
        headers: { "X-Idempotency-Key": key },
      });
      this.apply(data);
      return data;
    },
    async transition(action: "pause" | "resume" | "finish") {
      if (!this.session) return null;
      const data = await api<FocusSession>(`/focus/sessions/${this.session.id}/transition`, {
        method: "POST",
        body: { action, expected_version: this.session.version },
      });
      this.apply(data);
      return data;
    },
  },
});
