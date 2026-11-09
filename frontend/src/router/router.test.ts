import { describe, expect, it } from "vitest";
import { router } from "./index";

describe("F1 increment-1 routes", () => {
  it("resolves graduation/track/services", () => {
    expect(router.resolve("/graduation").name).toBe("graduation");
    expect(router.resolve("/track").name).toBe("track");
    expect(router.resolve("/services").name).toBe("services");
  });
  it("rail only where panels teleport: graduation on, track/services off", () => {
    expect(router.resolve("/graduation").meta.rail).toBe(true);
    expect(router.resolve("/track").meta.rail).toBe(false);
    expect(router.resolve("/services").meta.rail).toBe(false);
  });
});