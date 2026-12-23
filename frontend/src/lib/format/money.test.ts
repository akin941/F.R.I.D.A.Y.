import { describe, expect, it } from "vitest";
import { formatDay, formatUsd } from "@/lib/format/money";

describe("formatUsd", () => {
  it.each([
    ["1.24", "1,24 $"],
    ["10.00", "10 $"],
    ["0.00", "0 $"],
    ["12.50", "12,50 $"],
    ["1234.50", "1.234,50 $"],
  ])("%s", (amount, text) => {
    expect(formatUsd(amount)).toBe(text);
  });
});

describe("formatDay", () => {
  it("is the calendar day in every time zone", () => {
    expect(formatDay("2027-01-01")).toBe("1 Ocak");
    expect(formatDay("2026-03-01")).toBe("1 Mart");
  });
});
