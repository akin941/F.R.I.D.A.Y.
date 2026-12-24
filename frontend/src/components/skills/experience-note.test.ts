import { describe, expect, it } from "vitest";
import { experienceNote, PROPOSER_LABELS } from "@/lib/api/skills";

// Phase 18 D3: an experience proposal on /skills is labelled in Friday's
// words only (never model text); a patch shows as the usual diff.

describe("experienceNote", () => {
  it("describes an experience version without model text", () => {
    expect(experienceNote({ kind: "experience", action: "new", sources: ["a", "b"] })).toBe(
      "Deneyimden yeni beceri önerisi · 2 konuşmadan",
    );
    expect(experienceNote({ kind: "experience", action: "patch", sources: ["a"] })).toBe(
      "Deneyimden düzeltme önerisi · 1 konuşmadan",
    );
    expect(experienceNote({ kind: "experience", action: "<script>" })).toBe(
      "Deneyimden yeni beceri önerisi · 0 konuşmadan",
    );
    expect(experienceNote({ kind: "playbook" })).toBeNull();
    expect(experienceNote(null)).toBeNull();
  });

  it("labels the experience proposer", () => {
    expect(PROPOSER_LABELS.experience).toBe("Deneyimden öneri");
  });
});
