import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { tr, type SetupWords } from "@/lib/i18n/tr";

const ROOT = path.resolve(__dirname, "../../../..");
const words: Record<string, SetupWords> = tr.setup.reasons;

/** The backend's closed table, read from source: `"brain.ready": READY,`. */
function backendReasons(): Record<string, string> {
  const source = readFileSync(path.join(ROOT, "backend/config/setup_page.py"), "utf8");
  return Object.fromEntries(
    [...source.matchAll(/^ {4}"([a-z]+\.[a-z_]+)": ([A-Z]+),$/gm)].map((m) => [
      m[1]!,
      m[2]!.toLowerCase(),
    ]),
  );
}

describe("the words of the setup page", () => {
  const reasons = backendReasons();

  it("cover exactly the reasons the backend can give", () => {
    expect(Object.keys(reasons).length).toBeGreaterThan(15);
    expect(Object.keys(words).sort()).toEqual(Object.keys(reasons).sort());
  });

  it("name a step where the owner has something to do, and only there", () => {
    for (const [reason, state] of Object.entries(reasons)) {
      expect(Boolean(words[reason]!.step), reason).toBe(["missing", "trouble"].includes(state));
    }
  });

  it("say how to switch on what is off, and how to leave out what is optional", () => {
    for (const [reason, state] of Object.entries(reasons)) {
      const { hint } = words[reason]!;
      if (reason === "mac.stopped" || !/^(voice|mac)\./.test(reason)) {
        expect(hint, reason).toBeUndefined();
        continue;
      }
      const setting = reason.startsWith("voice.") ? "FRIDAY_START_VOICE" : "FRIDAY_START_MAC_APP";
      if (state === "ready") expect(hint, reason).toBeUndefined();
      else if (state === "off") expect(hint, reason).toMatch(`${setting} satırını sil`);
      else expect(hint, reason).toMatch(`${setting}=false satırını ekle`);
    }
  });

  it("promise nothing about the Mac app that the page cannot know", () => {
    const away = words["mac.away"]!.step!.text;
    expect(away).toContain("Açılmazsa imzasının süresi dolmuş olabilir");
    for (const reason of ["mac.away", "mac.not_paired"]) {
      expect(words[reason]!.step!.text).toContain("docs/runbooks/friday-start.md");
    }
    const guide = readFileSync(path.join(ROOT, "docs/runbooks/friday-start.md"), "utf8");
    expect(guide).toMatch(/^### FridayNode/m);
  });

  it("name only commands, guides and buttons that exist", () => {
    const makefile = readFileSync(path.join(ROOT, "Makefile"), "utf8");
    for (const [reason, { step }] of Object.entries(words)) {
      if (!step) continue;
      if ("command" in step) {
        const target = /^make ([a-z-]+)$/.exec(step.command)?.[1];
        const guide = /^open -e (docs\/runbooks\/[a-z-]+\.md)$/.exec(step.command)?.[1];
        expect(Boolean(target) || Boolean(guide), reason).toBe(true);
        if (target) expect(makefile).toContain(`\n${target}:`);
        if (guide) expect(existsSync(path.join(ROOT, guide)), guide).toBe(true);
      } else {
        expect(step.href, reason).toBe("/devices");
      }
      for (const [file] of step.text.matchAll(/docs\/runbooks\/[a-z-]+\.md/g)) {
        expect(existsSync(path.join(ROOT, file)), file).toBe(true);
      }
    }
    expect(words["mac.not_paired"]!.step!.text).toContain(`“${tr.nodes.pairStrong}”`);
  });
});
