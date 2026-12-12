import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  class ApiError extends Error {
    code: string;
    status: number;
    constructor(code: string, message: string, status = 400) {
      super(message);
      this.code = code;
      this.status = status;
    }
  }
  return { ...actual, api: vi.fn(), setCsrf: vi.fn(), ApiError };
});

vi.mock("element-plus", () => ({
  ElMessage: { info: vi.fn(), success: vi.fn(), warning: vi.fn(), error: vi.fn() },
}));

import { api, ApiError, setCsrf } from "../api/client";
import { useAuth } from "../stores/auth";
import LoginPage from "./LoginPage.vue";

const mockedApi = api as unknown as ReturnType<typeof vi.fn>;
const mockedSetCsrf = setCsrf as unknown as ReturnType<typeof vi.fn>;

const REGISTER_RESPONSE = {
  user: {
    id: 9,
    username: "newstudent",
    role: "student",
    display_name: "新同学",
    department: "",
    grade: "",
  },
  csrf_token: "csrf-register",
  expires_at: "2026-11-18T00:00:00Z",
  demo_mode: true,
  model_provider: "mock",
};

const LOGIN_RESPONSE = {
  user: {
    id: 3,
    username: "2023001",
    role: "student",
    display_name: "演示学生",
    department: "人工智能学院",
    grade: "2023级",
  },
  csrf_token: "csrf-login",
  demo_mode: true,
  model_provider: "mock",
};

async function mountPage(query = "", demoMode = true) {
  const pinia = createPinia();
  setActivePinia(pinia);
  // 交互类用例以“服务端已确认演示模式”为前提显式打开演示区；
  // 真实未登录首屏（默认隐藏 + 真实 fetchMe 401）见 LoginPage.first-screen.test.ts。
  const auth = useAuth(pinia);
  auth.demoMode = demoMode;
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/login", component: LoginPage },
      { path: "/today", component: { template: "<div />" } },
      { path: "/plans", component: { template: "<div />" } },
      { path: "/admin/overview", component: { template: "<div />" } },
    ],
  });
  await router.push(`/login${query}`);
  await router.isReady();
  const wrapper = mount(LoginPage, { global: { plugins: [pinia, router] } });
  return { wrapper, router, auth };
}

function buttonByText(wrapper: Awaited<ReturnType<typeof mountPage>>["wrapper"], text: string) {
  const button = wrapper.findAll("button").find((item) => item.text().includes(text));
  if (!button) throw new Error(`button not found: ${text}`);
  return button;
}

async function openRegister(wrapper: Awaited<ReturnType<typeof mountPage>>["wrapper"]) {
  await buttonByText(wrapper, "注册新账号").trigger("click");
}

async function fillRegister(
  wrapper: Awaited<ReturnType<typeof mountPage>>["wrapper"],
  values: { username: string; password: string; confirm: string; displayName?: string },
) {
  await wrapper.find('input[name="username"]').setValue(values.username);
  await wrapper.find('input[name="display_name"]').setValue(values.displayName ?? "");
  await wrapper.find('input[name="password"]').setValue(values.password);
  await wrapper.find('input[name="confirm_password"]').setValue(values.confirm);
}

async function submit(wrapper: Awaited<ReturnType<typeof mountPage>>["wrapper"]) {
  await wrapper.find("form").trigger("submit");
  await flushPromises();
}

function errorText(wrapper: Awaited<ReturnType<typeof mountPage>>["wrapper"]): string {
  return wrapper
    .findAll(".login__error")
    .map((node) => node.text())
    .join(" ");
}

beforeEach(() => {
  mockedApi.mockReset();
  mockedSetCsrf.mockReset();
});

const LOCAL_REJECTIONS: Array<[string, string, string, string]> = [
  ["ab", "Student12345", "Student12345", "用户名需为 3–32 位"],
  ["has space", "Student12345", "Student12345", "用户名只能包含字母、数字、下划线或连字符"],
  ["admin", "Student12345", "Student12345", "该用户名不可用，请更换"],
  ["newstudent1", "abcdefgh", "abcdefgh", "密码需同时包含字母和数字"],
  ["newstudent1", "12345678", "12345678", "密码需同时包含字母和数字"],
  ["newstudent1", "short1", "short1", "密码长度需为 8–128 位"],
  ["newstudent1", "newstudent1", "newstudent1", "密码不能与用户名相同"],
  ["newstudent1", "admin123456", "admin123456", "该密码过于常见，请更换"],
  ["newstudent1", "Student12345", "Student54321", "两次输入的密码不一致"],
];

const SERVER_ERRORS: Array<[ApiError, string]> = [
  [new ApiError("USERNAME_TAKEN", "该用户名已被使用", 409), "该用户名已被使用"],
  [new ApiError("WEAK_PASSWORD", "密码需同时包含字母和数字", 400), "密码需同时包含字母和数字"],
  [new ApiError("RATE_LIMITED", "注册尝试过于频繁，请稍后再试", 429), "操作过于频繁，请稍后再试"],
];

describe("LoginPage registration entry", () => {
  it("switches between login and register forms without breaking the login flow", async () => {
    mockedApi.mockResolvedValue(LOGIN_RESPONSE);
    const { wrapper, router, auth } = await mountPage();

    expect(wrapper.find('input[name="display_name"]').exists()).toBe(false);
    await buttonByText(wrapper, "学生 2023").trigger("click");
    expect((wrapper.find('input[name="username"]').element as HTMLInputElement).value).toBe("2023001");
    expect((wrapper.find('input[name="password"]').element as HTMLInputElement).value).toBe("student123456");

    await submit(wrapper);
    expect(mockedApi).toHaveBeenCalledWith("/auth/login", {
      method: "POST",
      body: { username: "2023001", password: "student123456" },
    });
    expect(auth.user?.username).toBe("2023001");
    expect(router.currentRoute.value.path).toBe("/today");

    await openRegister(wrapper);
    expect(wrapper.find('input[name="display_name"]').exists()).toBe(true);
    expect(wrapper.find('input[name="confirm_password"]').exists()).toBe(true);
    expect(await buttonByText(wrapper, "返回登录")).toBeTruthy();
  });

  it("registers, logs in immediately and redirects to the login target", async () => {
    mockedApi.mockResolvedValue(REGISTER_RESPONSE);
    const { wrapper, router, auth } = await mountPage("?redirect=/plans");
    await openRegister(wrapper);
    await fillRegister(wrapper, {
      username: "newstudent1",
      password: "Student12345",
      confirm: "Student12345",
      displayName: " 新同学 ",
    });
    await submit(wrapper);

    expect(mockedApi).toHaveBeenCalledWith("/auth/register", {
      method: "POST",
      body: { username: "newstudent1", password: "Student12345", display_name: "新同学" },
    });
    expect(mockedSetCsrf).toHaveBeenCalledWith("csrf-register");
    expect(auth.user?.username).toBe("newstudent");
    expect(auth.ready).toBe(true);
    expect(router.currentRoute.value.path).toBe("/plans");
    expect(errorText(wrapper)).toBe("");
  });

  it.each(LOCAL_REJECTIONS)(
    "rejects %s / %s locally before calling the backend",
    async (username, password, confirm, message) => {
      const { wrapper } = await mountPage();
      await openRegister(wrapper);
      await fillRegister(wrapper, { username, password, confirm });
      await submit(wrapper);

      expect(errorText(wrapper)).toContain(message);
      expect(mockedApi).not.toHaveBeenCalled();
    },
  );

  it.each(SERVER_ERRORS)("maps server error %# to a readable message", async (error, message) => {
    mockedApi.mockRejectedValue(error);
    const { wrapper } = await mountPage();
    await openRegister(wrapper);
    await fillRegister(wrapper, {
      username: "newstudent1",
      password: "Student12345",
      confirm: "Student12345",
    });
    await submit(wrapper);

    expect(errorText(wrapper)).toContain(message);
    expect(wrapper.find("form").exists()).toBe(true);
  });

  it("never writes the password to console logs", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((method) =>
      vi.spyOn(console, method),
    );
    try {
      mockedApi.mockResolvedValue(REGISTER_RESPONSE);
      const { wrapper } = await mountPage();
      await openRegister(wrapper);
      await fillRegister(wrapper, {
        username: "newstudent1",
        password: "SecretPass123",
        confirm: "SecretPass123",
      });
      await submit(wrapper);
      const written = spies
        .flatMap((spy) => spy.mock.calls.map((call) => call.map((item) => String(item)).join(" ")))
        .join("\n");
      expect(written).not.toContain("SecretPass123");
    } finally {
      spies.forEach((spy) => spy.mockRestore());
    }
  });
});

describe("LoginPage demo account section", () => {
  it("labels the demo accounts as demo-only in demo mode", async () => {
    const { wrapper } = await mountPage();
    const demo = wrapper.find(".login__demo");
    expect(demo.exists()).toBe(true);
    expect(demo.text()).toContain("演示账号（仅演示模式）");
    expect(demo.text()).toContain("学生 2023");
  });

  it("hides the demo accounts when demo_mode is false", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    useAuth().demoMode = false;
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/login", component: LoginPage }],
    });
    await router.push("/login");
    await router.isReady();
    const wrapper = mount(LoginPage, { global: { plugins: [pinia, router] } });
    expect(wrapper.find(".login__demo").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("演示账号");
  });
});
