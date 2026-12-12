import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { render, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PartList } from "@/components/workshop/PartList";
import { LabelOverlay } from "@/components/workshop/stage/LabelOverlay";
import type { WorkshopPart } from "@/lib/workshop/types";

/**
 * The Workshop frontend drill (Phase 7 brief D9, ADR-026 decision 3): no
 * execution sink anywhere in the Workshop's frontend code (static scan, no
 * allowlist), and hostile model text reaches the DOM only as literal text
 * (runtime). This file is excluded from the scan by its exact path.
 */

const SRC = path.resolve(__dirname, "../..");
const SELF = path.join(SRC, "components/workshop/drill.test.tsx");
const ROOTS = ["app/(shell)/workshop", "components/workshop", "lib/workshop", "app/api/workshop"];

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory()) return files(full);
    return /\.(ts|tsx|js|jsx|mjs)$/.test(name) ? [full] : [];
  });
}

const SINKS: [RegExp, string][] = [
  [/\beval\s*\(/, "eval("],
  [/\bnew\s+Function\b/, "new Function"],
  [/\bFunction\s*\(/, "Function("],
  [/\bset(?:Timeout|Interval)\s*\(\s*["'`]/, "setTimeout/setInterval with a string"],
  [/\bimport\s*\(\s*(?!\)|["'][^"'`$]*["']\s*\))/, "import( with a non-literal argument"],
  [/\bnew\s+Worker\b/, "new Worker"],
  [/\bBlob\s*\(/, "Blob("],
  [/URL\.createObjectURL/, "URL.createObjectURL"],
  [/innerHTML/, "innerHTML"],
  [/outerHTML/, "outerHTML"],
  [/insertAdjacentHTML/, "insertAdjacentHTML"],
  [/document\.write/, "document.write"],
  [/dangerouslySetInnerHTML/, "dangerouslySetInnerHTML"],
  [/srcdoc/i, "srcdoc"],
  [/<iframe/i, "<iframe"],
];

const SCANNED = ROOTS.flatMap((root) => files(path.join(SRC, root))).filter((file) => file !== SELF);

describe("Workshop drill, static", () => {
  it("scans every Workshop source (pages, components, lib, BFF routes)", () => {
    for (const root of ROOTS) {
      expect(SCANNED.some((file) => file.startsWith(path.join(SRC, root) + path.sep)), root).toBe(true);
    }
    expect(SCANNED.length).toBeGreaterThanOrEqual(20);
  });

  it.each(SCANNED.map((file) => [path.relative(SRC, file), file]))("%s has no execution sink", (_name, file) => {
    const text = readFileSync(file, "utf8");
    for (const [pattern, what] of SINKS) {
      expect(pattern.test(text), `${what} in ${file}`).toBe(false);
    }
  });

  it.each([
    ["eval(x)", "eval("],
    ["new Function('a')", "new Function"],
    ["Function('return 1')()", "Function("],
    ["setTimeout('alert(1)', 0)", "setTimeout/setInterval with a string"],
    ["setInterval(`x`, 1)", "setTimeout/setInterval with a string"],
    ["import(name)", "import( with a non-literal argument"],
    ["import(`./${x}`)", "import( with a non-literal argument"],
    ["new Worker(u)", "new Worker"],
    ["new Blob([s])", "Blob("],
    ["URL.createObjectURL(b)", "URL.createObjectURL"],
    ["el.innerHTML = s", "innerHTML"],
    ["el.outerHTML", "outerHTML"],
    ["el.insertAdjacentHTML('x', s)", "insertAdjacentHTML"],
    ["document.write(s)", "document.write"],
    ["<div dangerouslySetInnerHTML={x} />", "dangerouslySetInnerHTML"],
    ["<iframe srcDoc={s} />", "srcdoc"],
    ["<iframe src={s} />", "<iframe"],
  ])("the scanner catches %s", (snippet, what) => {
    expect(SINKS.filter(([pattern]) => pattern.test(snippet)).map(([, name]) => name)).toContain(what);
  });

  it("allows the stage's literal dynamic import and function timers", () => {
    for (const ok of ['import("@/components/workshop/stage/StageGL")', "setTimeout(() => go(), 5)", "typeof f === 'function'"]) {
      expect(SINKS.filter(([pattern]) => pattern.test(ok))).toEqual([]);
    }
  });
});

const HOSTILE = [
  "<img src=x onerror=alert(1)>",
  "</script><script>alert(1)</script>",
  "{{7*7}}",
  "${7*7}",
  "__import__('os').system('id')",
  '<iframe src="javascript:alert(1)"></iframe>',
];

function hostilePart(text: string, index: number): WorkshopPart {
  return {
    id: `p${index}`,
    kind: "box",
    params: { x: 1, y: 1, z: 1 },
    parent: null,
    transform: { position: [0, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1] },
    material: "steel",
    label: { text, anchor: "top" },
    animation: null,
  };
}

describe("Workshop drill, runtime", () => {
  afterEach(() => vi.restoreAllMocks());

  it("renders hostile labels as literal text in the part list and on the stage", () => {
    const evalSpy = vi.spyOn(globalThis, "eval");
    const functionSpy = vi.spyOn(globalThis, "Function");
    const parts = HOSTILE.map(hostilePart);
    const { container } = render(
      <div>
        <PartList parts={parts} skipped={new Set()} selected={null} onSelect={() => undefined} />
        <LabelOverlay labels={parts.map((p) => ({ id: p.id, text: p.label!.text }))} register={() => undefined} />
      </div>,
    );
    // Checked before any DOM query: jsdom's own selector engine compiles
    // its matchers with `Function`, which is the test harness, not the app.
    expect(evalSpy).not.toHaveBeenCalled();
    expect(functionSpy).not.toHaveBeenCalled();
    vi.restoreAllMocks();
    const listed = within(container).getAllByTestId("workshop-part-label").map((el) => el.textContent);
    expect(listed).toEqual(HOSTILE);
    const overlay = within(container).getByTestId("workshop-label-overlay");
    expect([...overlay.querySelectorAll("span")].map((el) => el.textContent)).toEqual(HOSTILE);
    expect(container.querySelectorAll("img, script, iframe")).toHaveLength(0);
  });
});
