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
 *
 * Phase 7b D12 (ADR-027 decision 7 amends ADR-026 decision 3): the image
 * sinks are banned everywhere in the tree too -- `toDataURL`, `toBlob`,
 * `convertToBlob`, `createImageBitmap`, `OffscreenCanvas`,
 * `FileReader`/`FileReaderSync`, `readAsDataURL`, `new Image(`, `.src =`,
 * `getContext(` and a data URL inside a string -- with ONE exact-path
 * exception: `src/lib/workshop/encode-image.ts` may use exactly
 * `createImageBitmap(`, `getContext("2d")` and `.toBlob(` (those three
 * forms are cut from its text before the same scan runs, so any other use
 * still fires). Its own test, which must mock those APIs, is excluded by
 * exact path like this file; the helper may be imported only by name and
 * only by `ReferencePicker.tsx` (branch 3, `encodeImage`) and
 * `stage/StageGL.tsx` (branch 5, `encodeCanvas` for the studio finish's
 * snapshot, which `FinishPanel.tsx` only appends to `FormData`).
 *
 * One more exact-path cut, not in the brief's text (reported as a
 * deviation): `WorkshopStage.tsx` has probed for WebGL since Phase 7 with
 * `getContext("webgl2")` / `getContext("webgl")` -- a capability check
 * that never reads pixels, which the new `getContext(` rule would
 * otherwise catch. Only those two forms are cut there; any other
 * `getContext(` (including "2d") still fires.
 */

const SRC = path.resolve(__dirname, "../..");
const SELF = path.join(SRC, "components/workshop/drill.test.tsx");
const ENCODER = path.join(SRC, "lib/workshop/encode-image.ts");
const ENCODER_TEST = path.join(SRC, "lib/workshop/encode-image.test.ts");
/** The exact forms the encoder may use (cut before its scan). */
const ENCODER_ALLOWED = ["createImageBitmap(", 'getContext("2d")', ".toBlob("];
/**
 * The only files that may import the encoder, each with the one name it
 * may import: the picture picker (branch 3) re-encodes a file with
 * `encodeImage`; the stage (branch 5) composites its snapshot with
 * `encodeCanvas`. (`FinishPanel.tsx` only receives the stage's snapshot
 * blob and appends it to `FormData`; it does not import the encoder.)
 */
const PICKER = path.join(SRC, "components/workshop/ReferencePicker.tsx");
const STAGE_GL = path.join(SRC, "components/workshop/stage/StageGL.tsx");
const FINISH_PANEL = path.join(SRC, "components/workshop/FinishPanel.tsx");
const ENCODER_IMPORTERS = [PICKER, STAGE_GL];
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
  // Phase 7b D12: the image sinks.
  [/\btoDataURL\b/, "toDataURL"],
  [/\btoBlob\b/, "toBlob"],
  [/\bconvertToBlob\b/, "convertToBlob"],
  [/\bcreateImageBitmap\b/, "createImageBitmap"],
  [/\bOffscreenCanvas\b/, "OffscreenCanvas"],
  [/\bFileReader(Sync)?\b/, "FileReader"],
  [/\breadAsDataURL\b/, "readAsDataURL"],
  [/\bnew\s+Image\s*\(/, "new Image("],
  [/\.src\s*=(?!=)/, ".src ="],
  [/\bgetContext\s*\(/, "getContext("],
  [/["'`]\s*data:[a-z]+\/[a-z0-9.+-]*[;,]/i, "data URL in a string"],
];

const STAGE = path.join(SRC, "components/workshop/WorkshopStage.tsx");
const STAGE_ALLOWED = ['getContext("webgl2")', 'getContext("webgl")'];
const ALLOWED: Record<string, string[]> = { [ENCODER]: ENCODER_ALLOWED, [STAGE]: STAGE_ALLOWED };

/** The text the scan sees: the allowed forms cut, by exact path only. */
function scannedText(file: string, text: string): string {
  const forms = ALLOWED[file];
  if (!forms) return text;
  return forms.reduce((rest, form) => rest.split(form).join(""), text);
}

const SCANNED = ROOTS.flatMap((root) => files(path.join(SRC, root))).filter(
  (file) => file !== SELF && file !== ENCODER_TEST,
);

describe("Workshop drill, static", () => {
  it("scans every Workshop source (pages, components, lib, BFF routes)", () => {
    for (const root of ROOTS) {
      expect(SCANNED.some((file) => file.startsWith(path.join(SRC, root) + path.sep)), root).toBe(true);
    }
    expect(SCANNED.length).toBeGreaterThanOrEqual(20);
  });

  it.each(SCANNED.map((file) => [path.relative(SRC, file), file]))("%s has no execution sink", (_name, file) => {
    const text = scannedText(file, readFileSync(file, "utf8"));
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
    ["canvas.toDataURL()", "toDataURL"],
    ["canvas.toBlob(cb)", "toBlob"],
    ["offscreen.convertToBlob()", "convertToBlob"],
    ["await createImageBitmap(file)", "createImageBitmap"],
    ["new OffscreenCanvas(1, 1)", "OffscreenCanvas"],
    ["new FileReader()", "FileReader"],
    ["new FileReaderSync()", "FileReader"],
    ["reader.readAsDataURL(f)", "readAsDataURL"],
    ["const i = new Image()", "new Image("],
    ["img.src = url", ".src ="],
    ["img.src=url", ".src ="],
    ['canvas.getContext("webgl")', "getContext("],
    ['const u = "data:image/png;base64,AAAA"', "data URL in a string"],
    ["const u = `data:text/html,<b>x</b>`", "data URL in a string"],
    ["const u = ' data:image/svg+xml;utf8,<svg/>'", "data URL in a string"],
  ])("the scanner catches %s", (snippet, what) => {
    expect(SINKS.filter(([pattern]) => pattern.test(snippet)).map(([, name]) => name)).toContain(what);
  });

  it("allows the stage's literal dynamic import and function timers", () => {
    for (const ok of [
      'import("@/components/workshop/stage/StageGL")',
      "setTimeout(() => go(), 5)",
      "typeof f === 'function'",
      // The data-URL rule fires on a string, not on an object key or a label.
      "const body = { data: x }",
      "{ data: response.data }",
      "label: 'data: yok'",
      "if (img.src === url) go()",
    ]) {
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

describe("Workshop drill, the encoder exception (Phase 7b D12)", () => {
  const encoderText = readFileSync(ENCODER, "utf8");

  it("covers exactly one path, and that file uses only the three allowed forms", () => {
    expect(SCANNED).toContain(ENCODER);
    // Every other scanned file gets no exception at all.
    for (const file of SCANNED.filter((f) => f !== ENCODER)) {
      for (const form of ENCODER_ALLOWED) {
        expect(scannedText(file, `x.${form}y`)).toBe(`x.${form}y`);
      }
    }
    // The cut text of the encoder is clean (the per-file test above) and
    // the encoder really uses each allowed form.
    for (const form of ENCODER_ALLOWED) expect(encoderText).toContain(form);
  });

  it("still fires on any other image sink inside the encoder", () => {
    for (const [snippet, what] of [
      ["canvas.toDataURL()", "toDataURL"],
      ["offscreen.convertToBlob()", "convertToBlob"],
      ["new OffscreenCanvas(1, 1)", "OffscreenCanvas"],
      ["const i = new Image()", "new Image("],
      ['canvas.getContext("webgl2")', "getContext("],
      ["const fn = createImageBitmap;", "createImageBitmap"],
      ["new Blob([x])", "Blob("],
      ["URL.createObjectURL(b)", "URL.createObjectURL"],
      ['const u = "data:image/png;base64,AA"', "data URL in a string"],
    ] as const) {
      const text = scannedText(ENCODER, encoderText + "\n" + snippet);
      expect(SINKS.filter(([pattern]) => pattern.test(text)).map(([, name]) => name)).toContain(what);
    }
  });

  it("is imported by name only, and only by the picture picker and the stage", () => {
    const importers = files(SRC).filter((file) => {
      // App code only: a test may mock the module by its path.
      if (file === ENCODER || /\.test\.tsx?$/.test(file)) return false;
      return /lib\/workshop\/encode-image/.test(readFileSync(file, "utf8"));
    });
    expect(importers.sort()).toEqual([...ENCODER_IMPORTERS].sort());
    for (const file of importers) {
      const text = readFileSync(file, "utf8");
      expect(text).not.toMatch(/import\s*\*\s*as\s+\w+\s+from\s*"@\/lib\/workshop\/encode-image"/);
      // The encoder's output is a request body only: never put on a DOM property.
      expect(text).not.toMatch(/\.(src|href|srcset|poster)\s*=(?!=)/);
      expect(text).not.toMatch(/\b(src|href|srcSet)=\{[^}]*\b(encoded|blob|image|snapshot)\b/);
    }
    // The picker: `encodeImage` only, its blob only reaches `FormData.append`.
    const picker = readFileSync(PICKER, "utf8");
    expect(picker).toMatch(/import\s*\{[^}]*\bencodeImage\b[^}]*\}\s*from\s*"@\/lib\/workshop\/encode-image"/);
    const uses = picker.match(/\bencoded\.blob\b/g) ?? [];
    const appended = picker.match(/\.append\("image", encoded\.blob,/g) ?? [];
    expect(uses.length).toBeGreaterThan(0);
    expect(appended.length).toBe(uses.length);
    // The stage: `encodeCanvas` only (PNG, with the background), returned as is.
    const stage = readFileSync(STAGE_GL, "utf8");
    expect(stage).toMatch(/import\s*\{\s*encodeCanvas\s*\}\s*from\s*"@\/lib\/workshop\/encode-image"/);
    expect(stage.match(/\bencodeCanvas\(/g)).toHaveLength(1);
    expect(stage).toMatch(/return encodeCanvas\(gl\.domElement, \{ type: "image\/png", background \}\);/);
  });

  it("the finish panel's snapshot blob only reaches FormData.append", () => {
    const panel = readFileSync(FINISH_PANEL, "utf8");
    expect(panel).not.toMatch(/encode-image/);
    // The one call of the snapshot, and its blob appended as the `snapshot` part.
    expect(panel.match(/\bawait snapshot\(/g)).toHaveLength(1);
    expect(panel).toMatch(/image = await snapshot\(/);
    expect(panel).toMatch(/form\.append\("snapshot", image, "snapshot\.png"\);/);
    expect(panel.match(/\bimage\b[,)]/g)).toHaveLength(1); // only as the append argument
    expect(panel).not.toMatch(/\.(src|href|srcset|poster)\s*=(?!=)/);
    expect(panel).not.toMatch(/\b(src|href|srcSet)=\{[^}]*\bimage\b/);
  });
});

describe("Workshop drill, the stage's WebGL probe", () => {
  it("cuts only the two WebGL forms, and only in WorkshopStage.tsx", () => {
    const stageText = readFileSync(STAGE, "utf8");
    for (const form of STAGE_ALLOWED) expect(stageText).toContain(form);
    const probe = (file: string, snippet: string) =>
      SINKS.filter(([pattern]) => pattern.test(scannedText(file, snippet))).map(([, name]) => name);
    expect(probe(STAGE, 'canvas.getContext("webgl2")')).toEqual([]);
    expect(probe(STAGE, 'canvas.getContext("2d")')).toContain("getContext(");
    expect(probe(STAGE, "canvas.toBlob(cb)")).toContain("toBlob");
    expect(probe(path.join(SRC, "components/workshop/PromptBox.tsx"), 'c.getContext("webgl")')).toContain(
      "getContext(",
    );
  });
});
