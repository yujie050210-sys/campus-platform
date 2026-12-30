import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

const api = vi.hoisted(() => ({
  listProjects: vi.fn(),
  createProject: vi.fn(),
  getProjectSources: vi.fn(),
  replaceProjectSources: vi.fn(),
  listContextOptions: vi.fn(),
  listProjectConversations: vi.fn(),
  createProjectConversation: vi.fn(),
}));

/** 工作区身份可改：代次变化后旧状态必须清空。 */
const auth = vi.hoisted(() => ({ workspaceId: "ws-test", generation: 1 }));

vi.mock("../../api/projects", () => api);
vi.mock("../auth", () => ({ useAuth: () => auth }));

import { ApiError } from "../../api/client";
import { useProjects } from "../projects";
import type { ContextOption, ProjectSource } from "../../api/projects";

function option(overrides: Partial<ContextOption> = {}): ContextOption {
  return {
    kind: "file",
    source_id: "12",
    version: "v1",
    title: "教务规定.pdf",
    owner: "默认项目",
    preview: "第三条 ……",
    ...overrides,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
  auth.workspaceId = "ws-test";
  auth.generation = 1;
  for (const fn of Object.values(api)) fn.mockReset();
  api.listContextOptions.mockResolvedValue({ items: [], nextCursor: null, degraded: false, message: "" });
  api.listProjectConversations.mockResolvedValue([]);
});

describe("folio projects store", () => {
  it("keeps three states (本轮 / 会话固定 / 项目默认), merges by priority and toggles 仅用所选资料", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({ project_id: 1, revision: 3, items: [] });
    await store.loadProjectData(1);

    let rev = 3;
    api.replaceProjectSources.mockImplementation(
      async (projectId: number, input: { expected_revision: number; sources: ProjectSource[] }) => {
        rev += 1;
        return { project_id: projectId, revision: rev, items: input.sources };
      },
    );

    const file = option();
    const pack = option({ kind: "pack", source_id: "p1", title: "奖学金知识包" });
    await store.toggleOption(1, null, file, "turn");
    await store.toggleOption(1, null, pack, "session");
    expect(store.itemsFor(1, null)).toHaveLength(2);
    expect(store.stateOf(1, null, "file:12")).toBe("turn");
    expect(store.stateOf(1, null, "pack:p1")).toBe("session");
    // 本轮与会话固定都只属于当前槽：另一个会话看不到任何选择
    expect(store.itemsFor(1, 99)).toEqual([]);

    expect(store.onlySelected(1, null)).toBe(false);
    store.setOnlySelected(1, true, null);
    expect(store.onlySelected(1, null)).toBe(true);
    expect(store.onlySelected(1, 99)).toBe(false);
    expect(store.onlySelected(2, null)).toBe(false);

    // 同一资料提升为项目默认：只出现一次，并整体写入后端
    await store.setItemState(1, null, file, "project");
    expect(store.itemsFor(1, null)).toHaveLength(2);
    expect(store.stateOf(1, null, "file:12")).toBe("project");
    expect(api.replaceProjectSources).toHaveBeenLastCalledWith(1, {
      expected_revision: 3,
      sources: [expect.objectContaining({ kind: "file", source_id: "12", mode: "default" })],
    });

    // 移除项目默认项同样落库
    await store.removeItem(1, null, "file:12");
    expect(store.itemsFor(1, null).map((i) => i.source_id)).toEqual(["p1"]);
    expect(api.replaceProjectSources).toHaveBeenLastCalledWith(1, { expected_revision: 4, sources: [] });
  });

  it("does not write a late response back after switching to another project", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({ project_id: 1, revision: 1, items: [] });
    await store.loadProjectData(1);

    const late = deferred<{ project_id: number; revision: number; items: ProjectSource[] }>();
    api.replaceProjectSources.mockReturnValueOnce(late.promise);
    const pending = store.setItemState(1, null, option(), "project");

    // 项目 1 的 PUT 还在途，用户切到项目 2
    api.getProjectSources.mockResolvedValue({
      project_id: 2,
      revision: 7,
      items: [{ kind: "pack", source_id: "p9", version: "v2", mode: "default" }],
    });
    api.listProjectConversations.mockResolvedValue([
      { id: 5, title: "项目2会话", context_mode: "per_turn", project_id: 2 },
    ]);
    await store.loadProjectData(2);
    expect(store.dataProjectId).toBe(2);

    late.resolve({
      project_id: 1,
      revision: 2,
      items: [{ kind: "file", source_id: "12", version: "v1", mode: "default" }],
    });
    await pending;

    expect(store.dataProjectId).toBe(2);
    expect(store.sources.map((s) => s.source_id)).toEqual(["p9"]);
    expect(store.sourcesRevision).toBe(7);
    expect(store.sessions.map((c) => c.id)).toEqual([5]);
    expect(store.sourcesError).toBe("");
  });

  it("serializes writes within one project and follows the chain's latest revision", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({ project_id: 1, revision: 1, items: [] });
    await store.loadProjectData(1);

    let rev = 1;
    api.replaceProjectSources.mockImplementation(
      async (projectId: number, input: { expected_revision: number; sources: ProjectSource[] }) => {
        if (input.expected_revision !== rev) throw new ApiError("REVISION_CONFLICT", "冲突", 409);
        rev += 1;
        return { project_id: projectId, revision: rev, items: input.sources };
      },
    );

    await Promise.all([
      store.setItemState(1, null, option({ source_id: "1" }), "project"),
      store.setItemState(1, null, option({ source_id: "2" }), "project"),
    ]);

    expect(api.replaceProjectSources).toHaveBeenCalledTimes(2);
    expect(store.sourcesError).toBe("");
    expect(store.sources.map((s) => s.source_id).sort()).toEqual(["1", "2"]);
    expect(store.sourcesRevision).toBe(3);
  });

  it("splits project sessions from the legacy history group", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({ project_id: 1, revision: 1, items: [] });
    api.listProjectConversations.mockResolvedValue([
      { id: 2, title: "新会话", context_mode: "per_turn", project_id: 1 },
      { id: 1, title: "旧会话", context_mode: "legacy", project_id: 1 },
    ]);
    await store.loadProjectData(1);

    expect(store.projectSessions.map((c) => c.id)).toEqual([2]);
    expect(store.legacySessions.map((c) => c.id)).toEqual([1]);
  });

  /* ---------------- F02-03 §7.2 状态隔离 ---------------- */

  it("isolates turn items, session pins, 仅用所选 and drafts by project + conversation slot", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({ project_id: 1, revision: 1, items: [] });
    await store.loadProjectData(1);

    const file = option();
    const pack = option({ kind: "pack", source_id: "p1", title: "奖学金知识包" });
    await store.toggleOption(1, 10, file, "turn");
    await store.toggleOption(1, 10, pack, "session");
    await store.toggleOption(1, 11, pack, "session");
    store.setOnlySelected(1, true, 10);
    store.setDraftFor(store.slotKey(1, 10), "会话10草稿");

    expect(store.itemsFor(1, 10).map((i) => `${i.kind}:${i.source_id}:${i.state}`)).toEqual([
      "file:12:turn",
      "pack:p1:session",
    ]);
    expect(store.itemsFor(1, 11).map((i) => `${i.kind}:${i.source_id}:${i.state}`)).toEqual(["pack:p1:session"]);
    expect(store.itemsFor(2, 10)).toEqual([]);
    expect(store.onlySelected(1, 10)).toBe(true);
    expect(store.onlySelected(1, 11)).toBe(false);
    expect(store.draftFor(store.slotKey(1, 10))).toBe("会话10草稿");
    expect(store.draftFor(store.slotKey(1, 11))).toBe("");

    // 在会话 10 移除固定项：不得跨会话移除（旧的 dropEverywhere 缺陷）
    await store.removeItem(1, 10, "pack:p1");
    expect(store.itemsFor(1, 10).map((i) => i.source_id)).toEqual(["12"]);
    expect(store.itemsFor(1, 11).map((i) => i.source_id)).toEqual(["p1"]);
  });

  it("uses a unique temp slot per new conversation and migrates it after creation", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({ project_id: 1, revision: 1, items: [] });
    await store.loadProjectData(1);

    const first = store.slotKey(1, null);
    await store.toggleOption(1, null, option(), "turn");
    await store.toggleOption(1, null, option({ kind: "pack", source_id: "p1" }), "session");
    store.setOnlySelected(1, true, null);
    store.setDraftFor(first, "新会话草稿");

    store.adoptNewSessionPins(1, 55);
    expect(store.itemsFor(1, 55).map((i) => `${i.source_id}:${i.state}`)).toEqual(["12:turn", "p1:session"]);
    expect(store.onlySelected(1, 55)).toBe(true);
    expect(store.draftFor(store.slotKey(1, 55))).toBe("新会话草稿");

    // 创建后的新会话槽是全新令牌：不复用上一个 "new"，也不残留旧选择
    const second = store.slotKey(1, null);
    expect(second).not.toBe(first);
    expect(store.itemsFor(1, null)).toEqual([]);
    expect(store.draftFor(second)).toBe("");

    // 再次「新建会话」：换新令牌并丢弃旧临时槽，已创建会话不受影响
    const dropped = store.beginNewConversation(1);
    expect(dropped).toBe(second);
    expect(store.slotKey(1, null)).not.toBe(second);
    expect(store.itemsFor(1, 55)).toHaveLength(2);
  });

  it("binds the option cache to workspace, generation, project, source and version", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({
      project_id: 1,
      revision: 1,
      items: [{ kind: "file", source_id: "12", version: "v1", mode: "default" }],
    });
    await store.loadProjectData(1);

    store.rememberOptions(1, [option({ version: "v1" })]);
    store.rememberOptions(2, [option({ version: "v2", title: "项目2的规定" })]);
    expect(Object.keys(store.optionCache).sort()).toEqual([
      "ws-test:1:1:file:12:v1",
      "ws-test:1:2:file:12:v2",
    ]);
    // 标题只取同项目候选：项目 2 的候选不得补到项目 1
    expect(store.itemsFor(1, null)[0].title).toBe("教务规定.pdf");

    auth.generation = 2;
    store.loadLocal();
    expect(store.optionCache).toEqual({});
    expect(store.turnItems).toEqual({});
    expect(store.sessionPins).toEqual({});
    expect(store.onlySelectedBySlot).toEqual({});
  });

  it("never migrates caches without full ownership and clears everything on reset", async () => {
    const mine = {
      kind: "file",
      source_id: "12",
      version: "v1",
      title: "教务规定.pdf",
      owner: "默认项目",
      preview: "",
      state: "turn",
    };
    // 别的归属（缺工作区/代次/项目）不进当前状态；旧 v1 键整体忽略
    localStorage.setItem(
      "folio.ctx.v2.ws-test.1",
      JSON.stringify({
        turn: { "1:c6": [mine], "other-ws:1:1:c6": [mine], "ws-test:1:1:c7": [mine] },
        session: { "ws-test:1:1:nold": [mine] },
        only: { "1:c6": true, "ws-test:1:1:c7": true },
      }),
    );
    localStorage.setItem("folio.turnItems.v1.ws-test.1", JSON.stringify({ "1:c6": [mine] }));

    // 重开页面：新的 store 实例从本机存储读取
    setActivePinia(createPinia());
    const store = useProjects();
    store.loadLocal();
    // 只有归属完整（工作区:代次:项目:会话）的键进入状态
    expect(Object.keys(store.turnItems)).toEqual(["ws-test:1:1:c7"]);
    expect(store.turnItems["ws-test:1:1:c7"]).toHaveLength(1);
    // 旧 v1 键（folio.turnItems.v1.*）与缺归属的键一律不迁入
    expect(store.itemsFor(1, 6)).toEqual([]);
    // 临时槽不跨页面复用
    expect(store.sessionPins).toEqual({});
    expect(Object.keys(store.onlySelectedBySlot)).toEqual(["ws-test:1:1:c7"]);

    store.rememberOptions(1, [option()]);
    store.resetLocal();
    expect(store.turnItems).toEqual({});
    expect(store.sessionPins).toEqual({});
    expect(store.onlySelectedBySlot).toEqual({});
    expect(store.defaultIncludes).toEqual({});
    expect(store.optionCache).toEqual({});
    expect(store.sources).toEqual([]);
    expect(store.sessions).toEqual([]);
    expect(store.sourcesReady).toBe(false);
    expect(store.sourcesRevision).toBe(0);
  });

  /* ---------------- F02-03 §3.1 / §7.3 最终清单与发送前置 ---------------- */

  it("builds the final turn list: 仅用所选 on → turn + session only, project defaults need explicit include", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({
      project_id: 1,
      revision: 4,
      items: [{ kind: "file", source_id: "28", version: "73", mode: "default", title: "申请规定" }],
    });
    await store.loadProjectData(1);

    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "session");
    await store.toggleOption(1, 36, option({ kind: "session", source_id: "31", version: "2026-12-29T08:00:00Z" }), "turn");

    // 关闭：合并项目默认 + 本轮 + 会话固定；会话固定提交为 fixed
    expect(store.turnSources(1, 36)).toEqual([
      { kind: "session", source_id: "31", version: "2026-12-29T08:00:00Z", mode: "default" },
      { kind: "pack", source_id: "p1", version: "d1", mode: "fixed" },
      { kind: "file", source_id: "28", version: "73", mode: "default" },
    ]);

    // 开启：只用本轮与会话固定
    store.setOnlySelected(1, true, 36);
    expect(store.finalItems(1, 36).map((i) => i.source_id)).toEqual(["31", "p1"]);
    expect(store.turnSources(1, 36).map((s) => s.source_id)).toEqual(["31", "p1"]);

    // 项目默认项须由用户显式加入本轮；项目默认本身保持挂载
    store.setDefaultIncluded(1, 36, "file:28", true);
    expect(store.turnSources(1, 36).map((s) => s.source_id)).toEqual(["31", "p1", "28"]);
    expect(store.itemsFor(1, 36).find((i) => i.source_id === "28")?.state).toBe("project");
    // 另一个会话未开启「仅用所选」：合并可见项目默认项，不带本会话的本轮与会话固定
    expect(store.turnSources(1, 37)).toEqual([
      { kind: "file", source_id: "28", version: "73", mode: "default" },
    ]);
  });

  it("clears only the submitted turn selections after success and keeps pins and defaults", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({
      project_id: 1,
      revision: 4,
      items: [{ kind: "file", source_id: "28", version: "73", mode: "default", title: "申请规定" }],
    });
    await store.loadProjectData(1);

    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "session");
    await store.toggleOption(1, 36, option({ kind: "session", source_id: "31", version: "t1" }), "turn");
    const submitted = store.turnSources(1, 36);

    // 发送期间用户又加了一个本轮选择：不在已提交清单里，必须保留
    await store.toggleOption(1, 36, option({ source_id: "99", version: "v9" }), "turn");
    store.clearSubmittedTurn(1, 36, submitted);

    expect(store.itemsFor(1, 36).map((i) => `${i.source_id}:${i.state}`)).toEqual([
      "99:turn",
      "p1:session",
      "28:project",
    ]);
  });

  it("forbids sending until a stale project default is refreshed and explicitly confirmed", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({
      project_id: 1,
      revision: 4,
      items: [{ kind: "file", source_id: "28", version: "73", mode: "default", title: "申请规定" }],
    });
    await store.loadProjectData(1);
    expect(await store.readyRevision(1)).toBe(4);

    // 刷新：GET 来源（过期 default 被隐藏）+ 候选（新版）；不 PUT、不改选择
    api.getProjectSources.mockResolvedValue({ project_id: 1, revision: 5, items: [] });
    api.listContextOptions.mockResolvedValue({
      items: [option({ kind: "file", source_id: "28", version: "74", title: "申请规定 v2" })],
      nextCursor: null,
      degraded: false,
      message: "",
    });
    const fresh = await store.refreshForTurn(1);
    expect(fresh.revision).toBe(5);
    expect(fresh.options[0].version).toBe("74");
    expect(api.replaceProjectSources).not.toHaveBeenCalled();
    expect(store.sources).toEqual([]);
    // 未确认前禁止发送
    await expect(store.readyRevision(1)).rejects.toThrow("请先确认刷新结果");

    // 候选降级：刷新失败，不得回退全库检索，发送保持禁止
    api.listContextOptions.mockResolvedValue({ items: [], nextCursor: null, degraded: true, message: "候选不可用" });
    await expect(store.refreshForTurn(1)).rejects.toThrow("候选不可用");
    expect(store.sourcesReady).toBe(false);
    await expect(store.readyRevision(1)).rejects.toThrow();

    // 重新载入后用户确认新版：显式 PUT 最新 revision 与完整确认清单
    api.listContextOptions.mockResolvedValue({
      items: [option({ kind: "file", source_id: "28", version: "74", title: "申请规定 v2" })],
      nextCursor: null,
      degraded: false,
      message: "",
    });
    await store.loadProjectData(1);
    api.replaceProjectSources.mockResolvedValue({
      project_id: 1,
      revision: 6,
      items: [{ kind: "file", source_id: "28", version: "74", mode: "default", title: "申请规定 v2" }],
    });
    const applied = await store.applyTurnRefresh(1, 36, {
      updates: [{ key: "file:28", kind: "file", source_id: "28", version: "74", title: "申请规定 v2" }],
      removes: [],
    });
    expect(api.replaceProjectSources).toHaveBeenLastCalledWith(1, {
      expected_revision: 5,
      sources: [{ kind: "file", source_id: "28", version: "74", mode: "default", title: "申请规定 v2" }],
    });
    expect(applied.revision).toBe(6);
    expect(await store.readyRevision(1)).toBe(6);
    expect(store.turnSources(1, 36)).toEqual([
      { kind: "file", source_id: "28", version: "74", mode: "default" },
    ]);
  });

  it("keeps session pins and project defaults when the user chooses remove on refresh", async () => {
    const store = useProjects();
    api.getProjectSources.mockResolvedValue({
      project_id: 1,
      revision: 4,
      items: [{ kind: "file", source_id: "28", version: "73", mode: "default", title: "申请规定" }],
    });
    await store.loadProjectData(1);
    await store.toggleOption(1, 36, option({ kind: "pack", source_id: "p1", version: "d1" }), "session");

    api.replaceProjectSources.mockResolvedValue({ project_id: 1, revision: 5, items: [] });
    await store.applyTurnRefresh(1, 36, { updates: [], removes: ["file:28"] });

    expect(api.replaceProjectSources).toHaveBeenLastCalledWith(1, { expected_revision: 4, sources: [] });
    expect(store.itemsFor(1, 36).map((i) => `${i.source_id}:${i.state}`)).toEqual(["p1:session"]);
  });

  it("refuses to send when the project source list is degraded", async () => {
    const store = useProjects();
    api.getProjectSources.mockRejectedValue(new Error("来源读取失败"));
    await store.loadProjectData(1);

    expect(store.sourcesReady).toBe(false);
    await expect(store.readyRevision(1)).rejects.toThrow("来源读取失败");
  });
});
