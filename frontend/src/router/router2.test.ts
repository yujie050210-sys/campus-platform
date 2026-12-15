import { describe, expect, it } from "vitest";
import { router } from "./index";

describe("F1 increment-2 routes", () => {
  it("resolves reader/admin-gaps and removes retired /track/compare", () => {
    expect(router.resolve("/library/1").name).toBe("library-doc");
    expect(router.resolve("/track/compare").name).toBe("not-found");
    expect(router.resolve("/admin/knowledge-gaps").name).toBe("admin-knowledge-gaps");
  });
  it("admin-gaps is accessible to the single workspace owner without role exclusivity", () => {
    expect(router.resolve("/admin/knowledge-gaps").meta.role).toBeUndefined();
  });
});
