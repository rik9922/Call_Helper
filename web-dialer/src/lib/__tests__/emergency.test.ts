import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { isEmergencyNumber, normalizeEmergencyTarget } from "../emergency.ts";

describe("emergency number guard", () => {
  it("blocks all emergency codes and formatting variants including +911", () => {
    const emergencyInputs = [
      "112",
      "911",
      "100",
      "101",
      "102",
      "108",
      "999",
      "+91112",
      "  +91 112 ",
      "+91-108",
      "+911",
      "+112",
      "+91911",
    ];
    for (const input of emergencyInputs) {
      assert.equal(isEmergencyNumber(input), true, `Expected ${input} to be blocked`);
    }
    assert.equal(normalizeEmergencyTarget("+911"), "911");
    assert.equal(normalizeEmergencyTarget("  +91 112 "), "112");
  });

  it("allows normal extensions and phone numbers", () => {
    const allowedInputs = ["1001", "1002", "1120", "9110", "+918000001001", "+919999000001", ""];
    for (const input of allowedInputs) {
      assert.equal(isEmergencyNumber(input), false, `Expected ${input} to be allowed`);
    }
  });
});
