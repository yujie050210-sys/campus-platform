import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/client", () => {
  class ApiError extends Error {
    code = "";
    status = 0;
  }
  return { api: vi.fn(), ApiError };
});

import { api } from "../api/client";
import type { DocumentSourceDetail, SourceRef } from "../api/types";
import SourceDrawer from "./SourceDrawer.vue";

const mockedApi = vi.mocked(api);

const mountedWrappers: ReturnType<typeof mount>[] = [];

function track(wrapper: ReturnType<typeof mount>) {
  mountedWrappers.push(wrapper);
  return wrapper;
}

function makeSourceRef(overrides: Partial<SourceRef> = {}): SourceRef {
  return {
    source_kind: "knowledge_version",
    source_id: 5,
    label: "奖学金管理办法 v2",
    scope: "campus",
    publisher: "学生处",
    source_url: null,
    file_name: "scholarship.pdf",
    file_sha256: "deadbeef12345678",
    captured_at: "2026-11-20T00:00:00Z",
    effective_at: "2026-09-01",
    expires_at: null,
    usable: true,
    availability_status: "usable",
    block_reason: null,
    ...overrides,
  };
}

function makeSourceDetail(overrides: Partial<DocumentSourceDetail> = {}): DocumentSourceDetail {
  return {
    citation_id: 1,
    citation_no: 1,
    title: "奖学金管理办法",
    publisher: "学生处",
    version_no: 2,
    scope: "campus",
    locator: { type: "page", page: 3 },
    locator_text: "第 3 页",
    quote: "国家奖学金奖励标准为每人每年8000元。",
    accessible: true,
    state: "available",
    withdrawn_reason: "",
    departments: [],
    grades: [],
    is_demo: false,
    ...overrides,
  };
}

beforeEach(() => {
  mockedApi.mockReset();
});

afterEach(() => {
  while (mountedWrappers.length > 0) {
    mountedWrappers.pop()?.unmount();
  }
});

describe("SourceDrawer", () => {
  it.each<[NonNullable<SourceRef["block_reason"]>, string]>([
    ["source_withdrawn", "来源已下架"],
    ["source_expired", "来源已过期"],
    ["source_not_effective", "来源尚未生效"],
    ["source_deleted", "来源已删除"],
    ["source_unlinked", "来源未关联"],
  ])("s1: renders %s alert when source_ref.usable is false", async (reason, expectedText) => {
    mockedApi.mockResolvedValueOnce(
      makeSourceDetail({
        source_ref: makeSourceRef({
          usable: false,
          availability_status: "blocked_by_source",
          block_reason: reason,
        }),
      }),
    );

    const wrapper = track(mount(SourceDrawer, { props: { citationId: 1 } }));
    await flushPromises();

    const alerts = wrapper.findAll(".alert");
    expect(alerts).toHaveLength(1);
    expect(alerts[0].text()).toContain(expectedText);
  });

  it("s2: falls back to legacy accessible=false and state=withdrawn when source_ref is absent", async () => {
    mockedApi.mockResolvedValueOnce(
      makeSourceDetail({ accessible: false, state: "deleted", quote: "" }),
    );
    const w1 = track(mount(SourceDrawer, { props: { citationId: 11 } }));
    await flushPromises();
    expect(w1.findAll(".alert")).toHaveLength(1);
    expect(w1.find(".alert").text()).toContain("来源已删除或不可访问");

    mockedApi.mockResolvedValueOnce(
      makeSourceDetail({
        accessible: true,
        state: "withdrawn",
        withdrawn_reason: "旧版作废",
      }),
    );
    const w2 = track(mount(SourceDrawer, { props: { citationId: 12 } }));
    await flushPromises();
    expect(w2.findAll(".alert")).toHaveLength(1);
    expect(w2.find(".alert").text()).toContain("来源已下架，本回答使用的是历史版本");
    expect(w2.find(".alert").text()).toContain("旧版作废");
  });

  it("s3 & c8 reverse: merges withdrawn alert into single banner with withdrawn_reason, keeps quote-block when accessible=true, and uses Priority 1 over accessible=false", async () => {
    // accessible=true + state=withdrawn + usable=false + is_demo=true
    mockedApi.mockResolvedValueOnce(
      makeSourceDetail({
        accessible: true,
        state: "withdrawn",
        withdrawn_reason: "已被 v3 替代",
        is_demo: true,
        source_ref: makeSourceRef({
          usable: false,
          availability_status: "blocked_by_source",
          block_reason: "source_withdrawn",
        }),
      }),
    );
    const w1 = track(mount(SourceDrawer, { props: { citationId: 21 } }));
    await flushPromises();

    const alerts1 = w1.findAll(".alert");
    expect(alerts1).toHaveLength(1);
    expect(alerts1[0].text()).toContain("来源已下架");
    expect(alerts1[0].text()).toContain("已被 v3 替代");
    expect(w1.find(".demo-note").exists()).toBe(true);
    // c8 反向证明：accessible=true 且 usable=false 时 quote-block 仍渲染
    expect(w1.find(".quote-block").exists()).toBe(true);
    expect(w1.find(".quote").text()).toContain("国家奖学金");

    // accessible=false + source_ref(usable=false, source_deleted) -> 仅 1 条横幅且走第 1 优先级文案
    mockedApi.mockResolvedValueOnce(
      makeSourceDetail({
        accessible: false,
        state: "deleted",
        quote: "",
        source_ref: makeSourceRef({
          usable: false,
          availability_status: "blocked_by_source",
          block_reason: "source_deleted",
        }),
      }),
    );
    const w2 = track(mount(SourceDrawer, { props: { citationId: 22 } }));
    await flushPromises();

    const alerts2 = w2.findAll(".alert");
    expect(alerts2).toHaveLength(1);
    expect(alerts2[0].find("strong").text()).toBe("来源已删除");
    expect(w2.find(".quote-block").exists()).toBe(false);
  });

  it("s4: hides quote-block whenever accessible is false", async () => {
    mockedApi.mockResolvedValueOnce(
      makeSourceDetail({ accessible: false, state: "deleted", quote: "不应暴露的私人正文" }),
    );
    const wrapper = track(mount(SourceDrawer, { props: { citationId: 31 } }));
    await flushPromises();

    expect(wrapper.find(".quote-block").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("不应暴露的私人正文");
  });

  /* ---------------- F02-03 §3.6 字符串引用与会话引用详情 ---------------- */

  it("f1: passes a numeric citation ID as a string path and adds project_id only when given", async () => {
    mockedApi.mockResolvedValueOnce(makeSourceDetail());
    track(mount(SourceDrawer, { props: { citationId: 91 } }));
    await flushPromises();
    expect(mockedApi).toHaveBeenLastCalledWith("/sources/91");

    mockedApi.mockResolvedValueOnce(makeSourceDetail());
    const w2 = track(mount(SourceDrawer, { props: { citationId: "91", projectId: 12 } }));
    await flushPromises();
    expect(mockedApi).toHaveBeenLastCalledWith("/sources/91?project_id=12");
    expect(w2.find(".source-title").text()).toBe("奖学金管理办法");
  });

  it("f2: renders a readable session citation with only the safe excerpt and no PDF reader button", async () => {
    mockedApi.mockResolvedValueOnce({
      kind: "session",
      citation_id: "s-501-2",
      citation_no: 2,
      scope: "project",
      title: "会话资料",
      source_conversation_id: 31,
      source_message_id: 706,
      role: "user",
      quote: "我记录的申请时间是本周五。",
      locator_text: "会话消息",
      accessible: true,
      masked: false,
    });
    const wrapper = track(mount(SourceDrawer, { props: { citationId: "s-501-2", projectId: 12 } }));
    await flushPromises();

    expect(mockedApi).toHaveBeenLastCalledWith("/sources/s-501-2?project_id=12");
    expect(wrapper.find('[data-testid="source-session-title"]').text()).toBe("会话资料");
    expect(wrapper.find('[data-testid="source-session-quote"]').text()).toContain("我记录的申请时间是本周五。");
    expect(wrapper.text()).toContain("会话消息");
    expect(wrapper.find('[data-testid="source-open-reader-btn"]').exists()).toBe(false);
    expect(wrapper.findAll(".alert")).toHaveLength(0);
  });

  it("f3: renders the safe mask for an unavailable session citation without leaking identity", async () => {
    mockedApi.mockResolvedValueOnce({
      kind: "session",
      citation_id: "s-501-2",
      citation_no: 2,
      accessible: false,
      masked: true,
      reason: "SOURCE_UNAVAILABLE",
      quote: "",
    });
    const wrapper = track(mount(SourceDrawer, { props: { citationId: "s-501-2", projectId: 12 } }));
    await flushPromises();

    expect(wrapper.find('[data-testid="source-session-masked"]').text()).toContain("会话资料已不可用");
    expect(wrapper.find('[data-testid="source-session-quote"]').exists()).toBe(false);
    expect(wrapper.text()).not.toContain("706");
    expect(wrapper.text()).not.toContain("31");
  });

  it("f4: never calls Number() on a session citation ID and refuses an invalid ID without a request", async () => {
    mockedApi.mockResolvedValueOnce({
      kind: "session",
      citation_id: "s-501-2",
      citation_no: 2,
      scope: "project",
      title: "会话资料",
      source_conversation_id: 31,
      source_message_id: 706,
      role: "assistant",
      quote: "摘录",
      locator_text: "会话消息",
      accessible: true,
      masked: false,
    });
    track(mount(SourceDrawer, { props: { citationId: "s-501-2" } }));
    await flushPromises();
    expect(mockedApi).toHaveBeenCalledTimes(1);
    expect(mockedApi.mock.calls[0][0]).toBe("/sources/s-501-2");

    mockedApi.mockClear();
    const w2 = track(mount(SourceDrawer, { props: { citationId: "s-abc" } }));
    await flushPromises();
    expect(mockedApi).not.toHaveBeenCalled();
    expect(w2.find(".error-text").text()).toContain("引用编号无效");
  });

  it("f5: discards a late response after switching to another citation", async () => {
    let resolveFirst!: (value: unknown) => void;
    mockedApi.mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolveFirst = res;
        }),
    );
    const wrapper = track(mount(SourceDrawer, { props: { citationId: 1 } }));
    await flushPromises();

    mockedApi.mockResolvedValueOnce(makeSourceDetail({ citation_id: 2, title: "第二条来源" }));
    await wrapper.setProps({ citationId: 2 });
    await flushPromises();
    expect(wrapper.find(".source-title").text()).toBe("第二条来源");

    resolveFirst(makeSourceDetail({ citation_id: 1, title: "迟到的旧来源" }));
    await flushPromises();
    expect(wrapper.find(".source-title").text()).toBe("第二条来源");
  });
});
