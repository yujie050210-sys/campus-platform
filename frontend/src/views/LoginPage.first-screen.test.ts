/**
 * B06-02 F2：真实 API client + 真实 Pinia + 真实 LoginPage 的未登录首屏。
 *
 * 不 mock ../api/client；只把全局 fetch 换成本地桩，让真实 client 完成 URL 拼接、
 * credentials、401 解析与 ApiError 映射。按真实路由守卫顺序先并行执行
 * fetchMe()（得到真实 401）与 fetchConfig()（公开配置），再挂载 LoginPage。
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createMemoryHistory, createRouter } from "vue-router";

import LoginPage from "./LoginPage.vue";
import { useAuth } from "../stores/auth";

type ServerConfig = { demo_mode: boolean; model_provider: string } | "unavailable";

function jsonResponse(status: number, body: unknown): Response {
  const text = JSON.stringify(body);
  return {
    status,
    ok: status >= 200 && status < 300,
    text: async () => text,
  } as unknown as Response;
}

function stubFetch(configResponse: () => Response) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url === "/api/v1/auth/me") {
      return jsonResponse(401, {
        code: "UNAUTHORIZED",
        message: "请先登录",
        request_id: "f2-first-screen",
        detail: {},
      });
    }
    if (url === "/api/v1/auth/config") {
      return configResponse();
    }
    throw new Error(`unexpected fetch: ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function mountWithConfigResponse(configResponse: () => Response) {
  const fetchMock = stubFetch(configResponse);
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuth(pinia);
  const defaultDemoMode = auth.demoMode;
  // 与 router/index.ts 的真实首屏顺序一致：身份探测与公开配置并行。
  await Promise.all([auth.fetchMe(), auth.fetchConfig()]);

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/login", component: LoginPage },
      { path: "/today", component: { template: "<div />" } },
    ],
  });
  await router.push("/login");
  await router.isReady();
  const wrapper = mount(LoginPage, { global: { plugins: [pinia, router] } });
  await flushPromises();
  return { wrapper, auth, fetchMock, defaultDemoMode };
}

async function mountFirstScreen(config: ServerConfig) {
  return mountWithConfigResponse(() => {
    if (config === "unavailable") {
      return jsonResponse(500, {
        code: "INTERNAL_ERROR",
        message: "服务暂时不可用",
        request_id: "f2-first-screen",
      });
    }
    return jsonResponse(200, config);
  });
}

/** HTTP 200，但响应体可以任意异常：用于验证 fetchConfig 的运行时严格校验。 */
async function mountWithRawConfig(body: unknown) {
  return mountWithConfigResponse(() => jsonResponse(200, body));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("LoginPage unauthenticated first screen (real API client)", () => {
  it("hides demo accounts when the server reports demo_mode=false and /auth/me is 401", async () => {
    const { wrapper, auth, fetchMock, defaultDemoMode } = await mountFirstScreen({
      demo_mode: false,
      model_provider: "mock",
    });

    expect(defaultDemoMode).toBe(false); // 保守默认：服务端响应前也不显示
    expect(auth.user).toBeNull();
    expect(auth.ready).toBe(true);
    expect(auth.demoMode).toBe(false);

    expect(wrapper.find(".login__demo").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("演示账号");
    expect(wrapper.text()).not.toContain("学生 2023");

    const calls = fetchMock.mock.calls as unknown as Array<[RequestInfo | URL, RequestInit | undefined]>;
    const urls = calls.map(([input]) => String(input));
    expect(urls).toContain("/api/v1/auth/me");
    expect(urls).toContain("/api/v1/auth/config");
    const meCall = calls.find(([input]) => String(input) === "/api/v1/auth/me");
    expect(meCall?.[1]?.credentials).toBe("include");
  });

  it("shows the labeled demo accounts when the public config says demo_mode=true", async () => {
    const { wrapper, auth } = await mountFirstScreen({ demo_mode: true, model_provider: "mock" });

    expect(auth.demoMode).toBe(true);
    expect(wrapper.find(".login__demo").exists()).toBe(true);
    expect(wrapper.find(".login__demo").text()).toContain("演示账号（仅演示模式）");
    expect(wrapper.find(".login__demo").text()).toContain("学生 2023");
  });

  it("stays hidden when the public config is unavailable (fail-closed)", async () => {
    const { wrapper, auth } = await mountFirstScreen("unavailable");

    expect(auth.demoMode).toBe(false);
    expect(wrapper.find(".login__demo").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("演示账号");
  });
});

const FAIL_CLOSED_CONFIGS: Array<[string, unknown]> = [
  ['demo_mode 为字符串 "false"', { demo_mode: "false", model_provider: "mock" }],
  ['demo_mode 为字符串 "true"', { demo_mode: "true", model_provider: "mock" }],
  ["demo_mode 为数字 1", { demo_mode: 1, model_provider: "mock" }],
  ["demo_mode 为数字 0", { demo_mode: 0, model_provider: "mock" }],
  ["demo_mode 为空数组", { demo_mode: [], model_provider: "mock" }],
  ["demo_mode 为空对象", { demo_mode: {}, model_provider: "mock" }],
  ["demo_mode 为 null", { demo_mode: null, model_provider: "mock" }],
  ["缺少 demo_mode 字段", { model_provider: "mock" }],
  ["响应体是字符串", "not-an-object"],
  ["响应体是数字", 42],
  ["响应体是 null", null],
];

describe("fetchConfig runtime type hardening (strict boolean only)", () => {
  it.each(FAIL_CLOSED_CONFIGS)(
    "keeps the demo section hidden when %s",
    async (_label, body) => {
      const { wrapper, auth, defaultDemoMode } = await mountWithRawConfig(body);

      expect(defaultDemoMode).toBe(false);
      expect(auth.user).toBeNull();
      expect(auth.ready).toBe(true);
      expect(auth.demoMode).toBe(false);
      expect(wrapper.find(".login__demo").exists()).toBe(false);
      expect(wrapper.text()).not.toContain("演示账号");
    },
  );

  it.each([
    ["数字", 123],
    ["null", null],
    ["对象", { value: "mock" }],
    ["数组", ["mock"]],
  ] as Array<[string, unknown]>)("does not put a non-string model_provider (%s) into the store", async (_label, provider) => {
    const { wrapper, auth } = await mountWithRawConfig({ demo_mode: true, model_provider: provider });

    expect(auth.demoMode).toBe(true);
    expect(auth.provider).toBe("mock");
    expect(wrapper.find(".login__demo").exists()).toBe(true);
  });

  it("adopts a valid string model_provider from the public config", async () => {
    const { auth } = await mountWithRawConfig({ demo_mode: false, model_provider: "openai-compatible" });

    expect(auth.demoMode).toBe(false);
    expect(auth.provider).toBe("openai-compatible");
  });
});
