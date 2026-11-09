import { describe, expect, it } from "vitest";
import { demoGraduation, loadGraduation, loadCert, demoServices } from "./features";

describe("mock features determinism", () => {
  it("loader returns stable deep-equal data", async () => {
    const a = await loadGraduation();
    const b = await loadGraduation();
    expect(a).toEqual(b);
    expect(a).toEqual(demoGraduation);
  });
  it("graduation has 8 requirement items with sourceRef", () => {
    expect(demoGraduation.items).toHaveLength(8);
    expect(demoGraduation.items.every((i) => i.sourceRef.length > 0)).toBe(true);
  });
  it("cert and services shapes present", async () => {
    const cert = await loadCert();
    expect(cert.targets.length).toBeGreaterThan(0);
    expect(demoServices.categories).toHaveLength(8);
    expect(demoServices.flow.steps).toHaveLength(4);
  });
});