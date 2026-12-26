import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../client", () => {
  class ApiError extends Error {
    code = "";
    status = 0;
  }
  return { api: vi.fn(), ApiError };
});

import { api } from "../client";
import {
  findConversationProject,
  formatOwnerLabel,
  formatScopeLabel,
  listContextOptions,
  parseContextOption,
  parseProjectList,
  parseSourcesResult,
  withProjectQuery,
} from "../projects";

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
});
