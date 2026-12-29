import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  continuityBadgeLabel,
  formatInrSavings,
  formatOffloadPct,
} from "../networkMetrics.ts";

describe("networkMetrics helpers", () => {
  it("formats INR savings safely with clamping", () => {
    assert.equal(formatInrSavings(0), "₹0.00");
    assert.equal(formatInrSavings(0.35), "₹0.35");
    assert.equal(formatInrSavings(12.3456), "₹12.35");
    assert.equal(formatInrSavings(-5), "₹0.00");
    assert.equal(formatInrSavings(Number.NaN), "₹0.00");
  });

  it("formats offload percentage safely with 0..100 clamping", () => {
    assert.equal(formatOffloadPct(0), "0.0%");
    assert.equal(formatOffloadPct(61.18), "61.2%");
    assert.equal(formatOffloadPct(145), "100.0%");
    assert.equal(formatOffloadPct(-10), "0.0%");
    assert.equal(formatOffloadPct(Number.POSITIVE_INFINITY), "0.0%");
  });

  it("returns accurate continuity badge states", () => {
    assert.deepEqual(continuityBadgeLabel(false, false), { label: "Disabled", healthy: false });
    assert.deepEqual(continuityBadgeLabel(false, true), { label: "Disabled", healthy: false });
    assert.deepEqual(continuityBadgeLabel(true, false), { label: "Reconnecting", healthy: false });
    assert.deepEqual(continuityBadgeLabel(true, true), { label: "Connected", healthy: true });
  });
});
