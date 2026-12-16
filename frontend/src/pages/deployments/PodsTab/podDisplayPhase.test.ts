import { describe, it, expect } from "vitest";
import { podDisplayPhase } from "./podDisplayPhase";

describe("podDisplayPhase", () => {
  it("shows a RUNNING pod that is not ready as NOT_READY", () => {
    expect(podDisplayPhase({ phase: "RUNNING", ready: false })).toBe(
      "NOT_READY",
    );
  });

  it("shows a RUNNING pod that is ready as RUNNING", () => {
    expect(podDisplayPhase({ phase: "RUNNING", ready: true })).toBe("RUNNING");
  });

  it("keeps the phase of a pod that is not RUNNING", () => {
    expect(podDisplayPhase({ phase: "PENDING", ready: false })).toBe("PENDING");
  });
});
