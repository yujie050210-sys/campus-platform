import { describe, expect, it } from "vitest";
import { router } from "./index";

describe("F1 increment-2 routes", () => {
  it("resolves reader/compare/admin-gaps", () => {
    expect(router.resolve("/library/1").name).toBe("library-doc");
    expect(router.resolve("/track/compare").name).toBe("track-compare");
    expect(router.resolve("/admin/knowledge-gaps").name).toBe("admin-knowledge-gaps");
  });
  it("admin-gaps requires admin role", () => {
    expect(router.resolve("/admin/knowledge-gaps").meta.role).toBe("admin");
  });
});
