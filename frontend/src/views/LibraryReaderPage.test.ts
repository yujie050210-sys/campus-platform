import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createRouter, createMemoryHistory } from "vue-router";
import LibraryReaderPage from "./LibraryReaderPage.vue";
import CitationPopover from "../components/v3/CitationPopover.vue";
import VersionDiffCard from "../components/v3/VersionDiffCard.vue";
import type { ReaderDocument } from "../api/types";

vi.mock("../api/client", () => {
  class ApiError extends Error {
    code: string;
    status: number;
    requestId: string;
    detail: Record<string, unknown>;
    constructor(code: string, message: string, status: number, requestId = "", detail: Record<string, unknown> = {}) {
      super(message);
      this.code = code;
      this.status = status;
      this.requestId = requestId;
      this.detail = detail;
    }
  }
  return {
    api: vi.fn(),
    ApiError,
    formatDate: (value: string | null | undefined) => (value ? value.slice(0, 10) : "—"),
  };
});

import { api, ApiError } from "../api/client";

const mockedApi = vi.mocked(api);

const READER = {
  id: 1,
  title: "重庆文理学院本科生学籍管理规定（演示）",
  category: "学籍管理",
  scope: "campus",
  is_demo: true,
  applies: true,
  applies_reason: "",
  version: {
    id: 11,
    document_id: 1,
    version_no: 1,
    status: "published",
    publisher: "教务处（演示）",
    effective_at: "2023-09-01",
    expires_at: null,
    grades: ["2023级"],
    departments: [],
    chunk_count: 2,
  },
  versions: [
    { id: 11, version_no: 1, status: "published", effective_at: "2023-09-01", departments: [], grades: ["2023级"], chunk_count: 2 },
    { id: 12, version_no: 2, status: "published", effective_at: "2024-09-01", departments: [], grades: ["2024级"], chunk_count: 3 },
  ],
  previous_version_no: null,
  version_changes: [{ field: "适用年级", old: "2023级", new: "2024级" }],
  sections: [
    {
      id: "s1",
      heading: "第一章 入学与注册",
      paragraphs: [
        {
          id: 1,
          text: "新生持录取通知书按期到校办理入学手续。",
          page: null,
          locator_text: "第一章 入学与注册 · 章节 #5",
          cited: 2,
          hit: true,
        },
        {
          id: 2,
          text: "未请假或者请假逾期者，视为放弃入学资格。",
          page: null,
          locator_text: "第一章 入学与注册 · 章节 #6",
          cited: 0,
          hit: false,
        },
      ],
    },
    {
      id: "s2",
      heading: "第二章 课程考核与成绩记载",
      paragraphs: [
        {
          id: 3,
          text: "学生每学期修读的课程总学分原则上不超过三十学分。",
          page: null,
          locator_text: "第二章 课程考核与成绩记载 · 章节 #9",
          cited: 1,
          hit: true,
        },
      ],
    },
  ],
  paragraph_count: 3,
  notice: "",
} as unknown as ReaderDocument;

const router = createRouter({
  history: createMemoryHistory(),
  routes: [
    { path: "/library", name: "library", component: { template: "<div />" } },
    { path: "/library/:docId", name: "library-doc", component: LibraryReaderPage },
  ],
});

async function mountPage(path = "/library/1") {
  await router.push(path);
  await router.isReady();
  const wrapper = mount(LibraryReaderPage, {
    attachTo: document.body,
    global: { plugins: [router] },
  });
  mounted = wrapper;
  await flushPromises();
  return wrapper;
}

let mounted: VueWrapper | null = null;

beforeEach(() => {
  mockedApi.mockReset();
  mockedApi.mockResolvedValue(READER);
});

afterEach(() => {
  mounted?.unmount();
  mounted = null;
});

describe("LibraryReaderPage", () => {
  it("loads a real document and opens the citation popover with keyboard support", async () => {
    const wrapper = await mountPage();
    expect(mockedApi).toHaveBeenCalledWith("/library/1");
    expect(wrapper.text()).toContain("学籍管理规定");
    expect(wrapper.findAll('a[href^="#"]')).toHaveLength(2);

    const hit = wrapper.findAll(".reader__para.is-hit")[0];
    expect(hit.attributes("role")).toBe("button");
    expect(hit.attributes("tabindex")).toBe("0");
    expect(hit.attributes("aria-expanded")).toBe("false");

    await hit.trigger("keydown", { key: "Enter" });
    await flushPromises();

    expect(hit.attributes("aria-expanded")).toBe("true");
    const popover = wrapper.findComponent(CitationPopover);
    expect(popover.exists()).toBe(true);
    expect(popover.text()).toContain("重庆文理学院本科生学籍管理规定");
    expect(popover.text()).toContain("v1 · 2023-09-01 生效");
    expect(document.activeElement?.getAttribute("aria-label")).toBe("关闭引用");

    await wrapper.find('[aria-label="关闭引用"]').trigger("click");
    await flushPromises();
    expect(wrapper.findComponent(CitationPopover).exists()).toBe(false);
    expect(document.activeElement).toBe(hit.element);
  });

  it("toggles the real version diff card", async () => {
    const wrapper = await mountPage();
    const toggle = wrapper.find(".reader__diff-toggle");
    expect(toggle.attributes("aria-expanded")).toBe("false");
    expect(wrapper.findComponent(VersionDiffCard).exists()).toBe(false);

    await toggle.trigger("click");
    const diff = wrapper.findComponent(VersionDiffCard);
    expect(diff.exists()).toBe(true);
    expect(diff.text()).toContain("适用年级");
    expect(diff.text()).toContain("2024级");

    await toggle.trigger("click");
    expect(wrapper.findComponent(VersionDiffCard).exists()).toBe(false);
  });

  it("requests a specific version when switching and follows route changes", async () => {
    const wrapper = await mountPage();
    const versions = wrapper.findAll(".reader__version");
    expect(versions).toHaveLength(2);
    expect(versions[0].attributes("aria-pressed")).toBe("true");

    await versions[1].trigger("click");
    await flushPromises();
    expect(mockedApi).toHaveBeenLastCalledWith("/library/1?version=12");
    expect(router.currentRoute.value.query.version).toBe("12");
  });

  it("shows an error state and retries", async () => {
    mockedApi.mockRejectedValueOnce(new ApiError("NOT_FOUND", "文档不存在或已不可访问", 404));
    const wrapper = await mountPage();
    expect(wrapper.text()).toContain("文档不存在或已不可访问");

    await wrapper.find(".reader__error button").trigger("click");
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledTimes(2);
    expect(wrapper.text()).toContain("学籍管理规定");
  });
});
