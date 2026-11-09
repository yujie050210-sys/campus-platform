import { describe, expect, it } from "vitest";
import { router } from "./index";

describe("F1 increment-1 routes", () => {
  it("resolves graduation/track/services", () => {
    expect(router.resolve("/graduation").name).toBe("graduation");
    expect(router.resolve("/track").name).toBe("track");
    expect(router.resolve("/services").name).toBe("services");
  });
});