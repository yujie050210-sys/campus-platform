import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../client", () => {
  class ApiError extends Error {
    code: string;
    status: number;
    constructor(code = "", message = "", status = 0) {
      super(message);
      this.code = code;
      this.status = status;
    }
  }
  return { api: vi.fn(), ApiError };
});

import { api, ApiError } from "../client";
import {
  createProjectConversation,
  findConversationProject,
  formatOwnerLabel,
  formatScopeLabel,
  listContextOptions,
  parseContextOption,
  parseProjectList,
  parseSourcesResult,
  parseTurnResponse,
  sendTurn,
  TURN_TIMEOUT_MS,
  withProjectQuery,
} from "../projects";
import { firstQueryValue, normalizeCitationId } from "../citations";

const mockedApi = vi.mocked(api);

beforeEach(() => {
  mockedApi.mockReset();
});

describe("projects api (codex/0016-project contract)", () => {
  it("parses context options leniently with scope + preview", () => {
    expect(
      parseContextOption({
        kind: "file",
        source_id: "12",
        version: "v3",
        title: "教务规定.pdf",
        scope: "campus",
        preview: "第三条 ……",
      }),
    ).toEqual({
      kind: "file",
      source_id: "12",
      version: "v3",
      title: "教务规定.pdf",
      owner: "校园资料",
      preview: "第三条 ……",
    });

    // scope=project → 当前项目
    expect(parseContextOption({ kind: "file", source_id: "1", version: "v1", scope: "project" })?.owner).toBe(
      "当前项目",
    );
    // 显式 owner 优先于 scope
    expect(
      parseContextOption({
        kind: "file",
        source_id: "1",
        version: "v1",
        owner: "奖学金项目",
        scope: "campus",
      })?.owner,
    ).toBe("奖学金项目");
    expect(
      parseContextOption({
        kind: "file",
        source_id: "1",
        version: "v1",
        project_name: "毕业设计",
        scope: "personal",
      })?.owner,
    ).toBe("毕业设计");
    // 未知 scope 不得原样漏英文
    expect(parseContextOption({ kind: "file", source_id: "1", version: "v1", scope: "shared" })?.owner).toBe("其他");
    expect(parseContextOption({ kind: "file", source_id: "1", version: "v1", scope: "toString" })?.owner).toBe("其他");

    // 数字 source_id、缺标题、未知类型
    expect(parseContextOption({ kind: "pack", source_id: 7, version: "v1" })).toMatchObject({
      kind: "pack",
      source_id: "7",
      title: "未命名资料",
      owner: "",
      preview: "",
    });
    expect(parseContextOption({ kind: "folder", source_id: "1" })).toBeNull();
    expect(parseContextOption(null)).toBeNull();
  });

  it("passes q / kinds / cursor / limit and degrades instead of throwing", async () => {
    mockedApi.mockResolvedValueOnce({
      items: [{ kind: "session", source_id: "3", version: "v1", title: "上次会话", scope: "personal", preview: "…" }],
      next_cursor: "session:3",
    });
    const ok = await listContextOptions(4, { q: "教务", kinds: ["file", "pack"], cursor: "file:1", limit: 20 });
    expect(mockedApi).toHaveBeenCalledWith(
      "/projects/4/context-options?q=%E6%95%99%E5%8A%A1&kinds=file%2Cpack&cursor=file%3A1&limit=20",
      expect.objectContaining({ timeoutMs: 8_000 }),
    );
    expect(ok.degraded).toBe(false);
    expect(ok.items[0].owner).toBe("个人资料");
    expect(ok.nextCursor).toBe("session:3");

    mockedApi.mockRejectedValueOnce(new Error("网络已断开"));
    const down = await listContextOptions(4);
    expect(down).toMatchObject({ items: [], nextCursor: null, degraded: true, message: "网络已断开" });
  });

  it("locates the owning project of an old deep link (legacy direct read, per_turn via project list)", async () => {
    mockedApi.mockResolvedValueOnce({ conversation: { project_id: 4 } });
    expect(await findConversationProject(9)).toBe(4);
    expect(mockedApi).toHaveBeenCalledWith("/conversations/9");

    // per_turn 会话直读 404：逐项目查会话列表
    mockedApi.mockReset();
    mockedApi.mockRejectedValueOnce(new Error("404"));
    mockedApi.mockResolvedValueOnce({ items: [{ id: 1, name: "默认项目", is_default: true }, { id: 2 }] });
    mockedApi.mockResolvedValueOnce({ items: [] });
    mockedApi.mockResolvedValueOnce({ items: [{ id: 77 }] });
    expect(await findConversationProject(77)).toBe(2);

    // 无项目 / 读取失败：null，调用方保持旧深链
    mockedApi.mockReset();
    mockedApi.mockResolvedValueOnce({ conversation: { project_id: null } });
    expect(await findConversationProject(5)).toBeNull();
    mockedApi.mockReset();
    mockedApi.mockRejectedValue(new Error("offline"));
    expect(await findConversationProject(5)).toBeNull();
  });

  it("formats scope and owner labels for display", () => {
    expect(formatScopeLabel("personal")).toBe("个人资料");
    expect(formatScopeLabel("campus")).toBe("校园资料");
    expect(formatScopeLabel("project")).toBe("当前项目");
    expect(formatScopeLabel("shared")).toBe("其他");
    expect(formatScopeLabel("")).toBe("");
    // 渲染层：解析后的中文标签与项目名原样显示；旧缓存里的英文键翻译；未知英文键 → 其他
    expect(formatOwnerLabel("校园资料")).toBe("校园资料");
    expect(formatOwnerLabel("默认项目")).toBe("默认项目");
    expect(formatOwnerLabel("campus")).toBe("校园资料");
    expect(formatOwnerLabel("shared")).toBe("其他");
    expect(formatOwnerLabel("")).toBe("");
  });

  it("parses project and source lists defensively", () => {
    expect(
      parseProjectList({
        items: [
          { id: 1, name: "默认项目", is_default: true, revision: 2 },
          { id: "x" },
          { id: 2, name: "  ", description: 5 },
        ],
      }),
    ).toEqual([
      expect.objectContaining({ id: 1, name: "默认项目", is_default: true, revision: 2 }),
      expect.objectContaining({ id: 2, name: "未命名项目", description: "5" }),
    ]);
    expect(parseSourcesResult({ revision: 5, items: [{ kind: "file", source_id: "1" }, { kind: "nope" }] }, 9)).toEqual({
      project_id: 9,
      revision: 5,
      items: [{ kind: "file", source_id: "1", version: "", mode: "default", title: undefined }],
    });
  });

  it("appends project_id only in project mode", () => {
    expect(withProjectQuery("/conversations/3/messages", 2)).toBe("/conversations/3/messages?project_id=2");
    expect(withProjectQuery("/conversations?x=1", 2)).toBe("/conversations?x=1&project_id=2");
    expect(withProjectQuery("/conversations/3/messages", null)).toBe("/conversations/3/messages");
  });

describe("F02-03 turns api (0017 contract)", () => {
  const okResponse = {
    turn: {
      id: 501,
      conversation_id: 36,
      project_id: 12,
      client_request_id: "turn-20261230-0001",
      project_revision: 4,
      created_at: "2026-12-30T08:00:00Z",
    },
    user: {
      id: 801,
      role: "user",
      request_id: "turn-20261230-0001",
      content: "结合这两份资料说明申请条件。",
      answer_status: null,
      reason_code: "",
      created_at: "2026-12-30T08:00:00Z",
      citations: [],
      feedback: null,
      masked: false,
    },
    assistant: {
      id: 802,
      role: "assistant",
      request_id: "turn-20261230-0001",
      content: "申请条件见规定第一条。[1] 你此前记录了申请时间。[2]",
      answer_status: "answered",
      reason_code: "OK",
      created_at: "2026-12-30T08:00:00Z",
      masked: false,
      citations: [
        {
          kind: "document",
          citation_id: 91,
          citation_no: 1,
          title: "申请规定",
          publisher: "教务处",
          version_no: 2,
          scope: "campus",
          locator_text: "第一条",
          accessible: true,
        },
        {
          kind: "session",
          citation_id: "s-501-2",
          citation_no: 2,
          scope: "project",
          title: "会话资料",
          source_conversation_id: 31,
          source_message_id: 706,
          role: "user",
          locator_text: "会话消息",
          accessible: true,
        },
      ],
      feedback: null,
    },
    context: {
      sources: [
        { kind: "file", source_id: "28", version: "73", mode: "fixed", used: true },
        { kind: "session", source_id: "31", version: "2026-12-29T08:00:00Z", mode: "default", used: true },
      ],
    },
    replayed: false,
  };

  it("sendTurn posts the final list to /turns with project_id, no only_selected, and a long timeout", async () => {
    mockedApi.mockResolvedValueOnce(okResponse);
    const result = await sendTurn(36, 12, {
      client_request_id: "turn-20261230-0001",
      content: "结合这两份资料说明申请条件。",
      expected_revision: 4,
      sources: [
        { kind: "file", source_id: "28", version: "73", mode: "fixed" },
        { kind: "session", source_id: "31", version: "2026-12-29T08:00:00Z", mode: "default" },
      ],
    });

    expect(mockedApi).toHaveBeenCalledWith("/conversations/36/turns?project_id=12", {
      method: "POST",
      body: {
        client_request_id: "turn-20261230-0001",
        content: "结合这两份资料说明申请条件。",
        expected_revision: 4,
        sources: [
          { kind: "file", source_id: "28", version: "73", mode: "fixed" },
          { kind: "session", source_id: "31", version: "2026-12-29T08:00:00Z", mode: "default" },
        ],
      },
      signal: undefined,
      timeoutMs: TURN_TIMEOUT_MS,
    });
    expect(result.replayed).toBe(false);
    expect(result.turn).toEqual({
      id: 501,
      conversation_id: 36,
      project_id: 12,
      client_request_id: "turn-20261230-0001",
      project_revision: 4,
      created_at: "2026-12-30T08:00:00Z",
    });
    // 字符串引用编号原样保留，不经过 Number()
    expect(result.assistant.citations[1].citation_id).toBe("s-501-2");
    expect(result.assistant.citations[0].citation_id).toBe(91);
    expect(result.context?.sources.map((source) => source.used)).toEqual([true, true]);
  });

  it("parses a masked 200 as a valid response with context=null", () => {
    const masked = {
      ...okResponse,
      assistant: { ...okResponse.assistant, content: "", citations: [], masked: true, mask_reason: "SOURCE_UNAVAILABLE" },
      context: null,
      replayed: true,
    };
    const parsed = parseTurnResponse(masked);
    expect(parsed.replayed).toBe(true);
    expect(parsed.context).toBeNull();
    expect(parsed.assistant.masked).toBe(true);
    expect(parsed.assistant.mask_reason).toBe("SOURCE_UNAVAILABLE");
    expect(parsed.assistant.citations).toEqual([]);
  });

  it("rejects an incomplete 200 as result-unknown (status 0) so the caller reconciles with the same request ID", () => {
    for (const bad of [
      null,
      {},
      { ...okResponse, turn: { ...okResponse.turn, id: 0 } },
      { ...okResponse, assistant: { ...okResponse.assistant, role: "user" } },
      { ...okResponse, replayed: "false" },
      { ...okResponse, user: undefined },
    ]) {
      let error: unknown = null;
      try {
        parseTurnResponse(bad);
      } catch (err) {
        error = err;
      }
      expect(error).toBeInstanceOf(ApiError);
      expect((error as ApiError).code).toBe("TURN_RESPONSE_INVALID");
      expect((error as ApiError).status).toBe(0);
    }
  });

  it("createProjectConversation always submits scope=project with per_turn, and reuses a caller key", async () => {
    mockedApi.mockResolvedValueOnce({
      id: 36,
      scope: "project",
      context_mode: "per_turn",
      project_id: 12,
      title: "课程资料整理",
    });
    await createProjectConversation(12, { title: "课程资料整理", idempotencyKey: "create-key-1" });
    expect(mockedApi).toHaveBeenLastCalledWith("/conversations", {
      method: "POST",
      body: { project_id: 12, context_mode: "per_turn", scope: "project", title: "课程资料整理" },
      headers: { "X-Idempotency-Key": "create-key-1" },
    });

    mockedApi.mockResolvedValueOnce({ id: 37, scope: "project", context_mode: "per_turn", project_id: 12 });
    await createProjectConversation(12);
    const call = mockedApi.mock.calls[mockedApi.mock.calls.length - 1];
    expect(call[1]?.body).toEqual({ project_id: 12, context_mode: "per_turn", scope: "project" });
    expect(String((call[1]?.headers as Record<string, string>)["X-Idempotency-Key"]).length).toBeGreaterThan(0);
  });

  it("keeps numeric and s-{turn}-{no} citation IDs as strings", () => {
    expect(normalizeCitationId(91)).toBe("91");
    expect(normalizeCitationId("91")).toBe("91");
    expect(normalizeCitationId("s-501-2")).toBe("s-501-2");
    expect(normalizeCitationId("s-0-2")).toBe("");
    expect(normalizeCitationId("s-501-2x")).toBe("");
    expect(normalizeCitationId("0")).toBe("");
    expect(normalizeCitationId(-1)).toBe("");
    expect(normalizeCitationId(1.5)).toBe("");
    expect(normalizeCitationId(null)).toBe("");
    expect(firstQueryValue(["s-501-2", "91"])).toBe("s-501-2");
    expect(firstQueryValue(undefined)).toBe("");
  });
});
});
