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

vi.mock("../../api/projects", () => api);
vi.mock("../auth", () => ({ useAuth: () => ({ workspaceId: "ws-test", generation: 1 }) }));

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
    // 会话固定只属于该会话
    expect(store.itemsFor(1, 99).map((i) => i.state)).toEqual(["turn"]);

    expect(store.onlySelected(1)).toBe(false);
    store.setOnlySelected(1, true);
    expect(store.onlySelected(1)).toBe(true);
    expect(store.onlySelected(2)).toBe(false);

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
});
