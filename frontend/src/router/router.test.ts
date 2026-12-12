import { describe, expect, it } from "vitest";
import { router } from "./index";

describe("F1 increment-1 routes", () => {
  it("resolves graduation/track", () => {
    expect(router.resolve("/graduation").name).toBe("graduation");
    expect(router.resolve("/track").name).toBe("track");
  });
  it("rail only where panels teleport: graduation on, track off", () => {
    expect(router.resolve("/graduation").meta.rail).toBe(true);
    expect(router.resolve("/track").meta.rail).toBe(false);
  });
  it("keeps /services as a legacy redirect to the assistant", () => {
    const record = router.getRoutes().find((item) => item.path === "/services");
    expect(record?.redirect).toBe("/assistant");
  });
});
