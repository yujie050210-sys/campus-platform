import { describe, expect, it } from "vitest";
import { router } from "./index";

describe("F1 increment-1 routes", () => {
  it("resolves graduation and removes retired /track", () => {
    expect(router.resolve("/graduation").name).toBe("graduation");
    expect(router.resolve("/track").name).toBe("not-found");
  });
  it("keeps rail enabled on graduation", () => {
    expect(router.resolve("/graduation").meta.rail).toBe(true);
  });
  it("keeps /services as a legacy redirect to the assistant", () => {
    const record = router.getRoutes().find((item) => item.path === "/services");
    expect(record?.redirect).toBe("/assistant");
  });
});
