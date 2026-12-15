import { describe, expect, it } from "vitest";
import { router } from "./index";

describe("R3 library governance, quality & legacy admin routes", () => {
  it("resolves reader, govern, quality, eval-report and removes retired /track/compare", () => {
    expect(router.resolve("/library/1").name).toBe("library-doc");
    expect(router.resolve("/library/govern").name).toBe("library-govern");
    expect(router.resolve("/library/quality").name).toBe("library-quality");
    expect(router.resolve("/library/quality/eval-report").name).toBe("library-eval-report");
    expect(router.resolve("/onboarding").name).toBe("onboarding");
    expect(router.resolve("/track/compare").name).toBe("not-found");
  });

  it("redirects legacy /admin/* list routes into library govern/quality without role exclusivity", () => {
    expect(router.resolve("/admin/overview").name).toBe("admin-overview");
    expect(router.resolve("/admin/knowledge-gaps").name).toBe("admin-knowledge-gaps");
    expect(router.resolve("/admin/knowledge-gaps").meta.role).toBeUndefined();
    expect(router.resolve("/admin/messages").name).toBe("admin-messages");
  });
});
