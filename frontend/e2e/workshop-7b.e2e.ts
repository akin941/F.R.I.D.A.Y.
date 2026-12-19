import { deflateSync } from "node:zlib";
import { test, expect, type Request } from "@playwright/test";
import { enroll } from "./voice-helpers";

/**
 * Phase 7b closeout: the Workshop follow-ups in the browser against a dev
 * backend with the fake provider (AI_FAKE_PROVIDER=true; `seed_ai_defaults`
 * flags the fake chat row `supports_vision` and the fake image row
 * `supports_image_reference`, D5 -- no real model is ever reached) and the
 * pack on (WORKSHOP_ENABLED=true; the spec skips if it is off).
 *
 * A web voice turn "Friday, bana bir saat mekanizması tasarla" (the chat
 * endpoint with `input_mode: "voice"`, as the voice controller sends it)
 * -> a voice draft on /workshop -> "Aç" prefills the box (no call) ->
 * "Gönder" -> build v1 -> "Görsel ekle" with a PNG carrying a `tEXt`
 * chunk (the served picture has none) -> "Gönder" -> v1 of a second build,
 * "görselden" on the receipt -> "Stüdyo fotoğrafı iste" -> the card on
 * /approvals -> "Onayla" -> the photograph in the finish list. Every
 * browser request stays on the app's own origin.
 *
 * The studio finish needs a rendered stage: Chromium runs WebGL on
 * SwiftShader here (software, no GPU).
 */

test.use({
  launchOptions: {
    args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
  },
});

const ASK = "Friday, bana bir saat mekanizması tasarla";
const PREFILL = "bana bir saat mekanizması tasarla";
const CANARY = "CANARY-E2E GPS 41.0082N 28.9784E";

function crc32(bytes: Buffer): number {
  let crc = ~0;
  for (const byte of bytes) {
    crc ^= byte;
    for (let k = 0; k < 8; k += 1) crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
  }
  return ~crc >>> 0;
}

function chunk(kind: string, body: Buffer): Buffer {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(body.length);
  const typed = Buffer.concat([Buffer.from(kind, "latin1"), body]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(typed));
  return Buffer.concat([length, typed, crc]);
}

/** A decodable 96 x 64 RGB PNG with a `tEXt` chunk holding the canary. */
function sketchWithText(): Buffer {
  const width = 96;
  const height = 64;
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header.set([8, 2, 0, 0, 0], 8);
  const rows: Buffer[] = [];
  for (let y = 0; y < height; y += 1) {
    const row = Buffer.alloc(1 + width * 3);
    for (let x = 0; x < width; x += 1) row.set(x > 20 && x < 76 && y > 12 && y < 52 ? [40, 40, 40] : [240, 240, 240], 1 + x * 3);
    rows.push(row);
  }
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header),
    chunk("tEXt", Buffer.from(`Comment\0${CANARY}`, "latin1")),
    chunk("IDAT", deflateSync(Buffer.concat(rows))),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

test("a voice draft, a picture build and an approved studio finish", async ({ page, baseURL }) => {
  test.setTimeout(150_000);
  const offOrigin: string[] = [];
  const origin = new URL(baseURL!).origin;
  page.on("request", (request: Request) => {
    const url = new URL(request.url());
    if (!["http:", "https:", "ws:", "wss:"].includes(url.protocol)) return;
    if (url.origin !== origin && url.hostname !== "localhost" && url.hostname !== "127.0.0.1") {
      offOrigin.push(url.origin);
    }
  });
  let callPosts = 0;
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/workshop/calls" && request.method() === "POST") callPosts += 1;
  });

  await enroll(page, "e2e workshop 7b browser");
  await page.goto("/workshop");
  await expect(page.getByRole("heading", { name: "Atölye", exact: true })).toBeVisible({ timeout: 15_000 });
  test.skip(
    await page.getByText("Atölye bu kurulumda kapalı.").isVisible(),
    "The Workshop pack is off on this stack: set WORKSHOP_ENABLED=true and restart.",
  );

  // 1. A web voice turn: the route answers with a fixed reply and a draft.
  const turn = await page.evaluate(async (ask) => {
    const workspaces = (await (await fetch("/api/workspaces")).json()) as
      | { id: string; type: string }[]
      | { results: { id: string; type: string }[] };
    const list = Array.isArray(workspaces) ? workspaces : workspaces.results;
    const personal = list.find((row) => row.type === "personal")!;
    const created = await fetch("/api/conversations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ workspace: personal.id }),
    });
    const conversation = (await created.json()) as { id: string };
    const response = await fetch(`/api/conversations/${conversation.id}/messages`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content: ask, input_mode: "voice" }),
    });
    return { status: response.status, body: await response.text() };
  }, ASK);
  expect(turn.status).toBe(200);
  expect(turn.body).toContain("Atölye için bir taslak hazırladım.");
  expect(turn.body).toContain('"handoff"');

  // 2. The draft strip: "Aç" prefills the box and sends nothing.
  await page.reload();
  const drafts = page.getByTestId("workshop-drafts");
  await expect(drafts).toBeVisible({ timeout: 15_000 });
  await drafts.getByRole("button", { name: "Aç" }).first().click();
  const prompt = page.getByLabel("Ne yapılsın ya da ne değişsin?");
  await expect(prompt).toHaveValue(PREFILL);
  await expect(page.getByTestId("workshop-draft-notice")).toBeVisible();
  expect(callPosts).toBe(0);

  // 3. "Gönder" (the owner's own click): build v1.
  const send = page.getByRole("button", { name: "Gönder" });
  const live = page.getByTestId("workshop-live");
  const firstPost = page.waitForResponse(
    (r) => new URL(r.url()).pathname === "/api/workshop/calls" && r.request().method() === "POST",
  );
  await send.click();
  const first = (await (await firstPost).json()) as { call: { build: string; kind: string; draft: string | null } };
  expect(first.call.kind).toBe("build");
  expect(first.call.draft).not.toBeNull();
  await expect(live).toHaveText("Sürüm 1 hazır.", { timeout: 30_000 });
  expect(callPosts).toBe(1);

  // 4. "Görsel ekle": the PNG's tEXt chunk never reaches the server's copy.
  const picker = page.getByTestId("workshop-reference-picker");
  await picker.getByTestId("workshop-reference-input").setInputFiles({
    name: "sketch.png",
    mimeType: "image/png",
    buffer: sketchWithText(),
  });
  const thumbnail = picker.getByTestId("workshop-reference-thumbnail");
  await expect(thumbnail).toBeVisible({ timeout: 15_000 });
  await expect(picker.getByTestId("workshop-reference-class")).toHaveText("görsel: yalnızca yerel");
  const src = await thumbnail.getAttribute("src");
  const served = await page.request.get(src!, { headers: { Accept: "image/*" } });
  expect(served.status()).toBe(200);
  const servedBytes = await served.body();
  expect(servedBytes.includes(Buffer.from("tEXt"))).toBe(false);
  expect(servedBytes.includes(Buffer.from("CANARY"))).toBe(false);

  // 5. Build from the picture: v1 of a second build, "görselden" on the receipt.
  await prompt.fill("bu çizimden bir saat yap");
  const secondPost = page.waitForResponse(
    (r) => new URL(r.url()).pathname === "/api/workshop/calls" && r.request().method() === "POST",
  );
  await send.click();
  const second = (await (await secondPost).json()) as { call: { build: string; kind: string } };
  expect(second.call.kind).toBe("build");
  expect(second.call.build).not.toBe(first.call.build);
  await expect(live).toHaveText("Sürüm 1 hazır.", { timeout: 30_000 });
  const receipt = page.getByTestId("workshop-receipt");
  await expect(receipt.getByText(/görselden/).first()).toBeVisible({ timeout: 15_000 });

  // 6. "Stüdyo fotoğrafı iste": a snapshot of the stage, one card, no image yet.
  await expect(page.getByText("Bu tarayıcıda 3B görünüm açılamadı.")).toHaveCount(0);
  const request = page.getByRole("button", { name: "Stüdyo fotoğrafı iste" });
  await expect(request).toBeEnabled({ timeout: 20_000 });
  const finishPost = page.waitForResponse(
    (r) => /\/api\/workshop\/builds\/[^/]+\/versions\/1\/finish$/.test(new URL(r.url()).pathname),
  );
  await request.click();
  const finished = await finishPost;
  expect(finished.status()).toBe(201);
  const finish = (await finished.json()) as { finish: { approval_request: string; state: string } };
  expect(finish.finish.state).toBe("pending");
  await expect(page.getByText("Kart oluşturuldu; Onaylar sayfasında onayla.")).toBeVisible();
  const items = page.getByTestId("workshop-finish-item");
  await expect(items.first().getByTestId("workshop-finish-state")).toHaveText("Onay bekliyor");

  // 7. Approve the card on /approvals (the second click).
  await page.goto("/approvals");
  const card = page.getByTestId(`approval-${finish.finish.approval_request}`);
  await expect(card).toBeVisible({ timeout: 15_000 });
  await card.getByRole("button", { name: "Onayla", exact: true }).click();
  // Wait for the decision itself. The open dialog hides the rest of the page
  // from role queries, so "no Onayla button on the card" already holds while
  // the POST is in flight, and leaving the page then aborts it: the card
  // stayed pending and no photograph was ever made.
  const decided = page.waitForResponse(
    (r) =>
      new URL(r.url()).pathname === `/api/approvals/requests/${finish.finish.approval_request}/approve` &&
      r.request().method() === "POST",
  );
  const dialog = page.getByRole("alertdialog");
  await dialog.getByRole("button", { name: "Evet, onayla" }).click();
  expect((await decided).status()).toBe(200);
  await expect(dialog).toHaveCount(0);
  await expect(card.getByRole("button", { name: "Onayla", exact: true })).toHaveCount(0, { timeout: 15_000 });

  // 8. Back on /workshop: the photograph is listed and served.
  await page.goto("/workshop");
  await page.getByRole("button", { name: "Son yapılar", exact: true }).click();
  const row = page.getByTestId(`workshop-build-${second.call.build}`);
  await expect(row).toBeVisible({ timeout: 15_000 });
  const open = row.getByRole("button", { name: "Aç", exact: true });
  if (await open.isEnabled()) await open.click();
  const photo = page.getByTestId("workshop-finish-photo").first();
  await expect(photo).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("workshop-finish-item").first().getByTestId("workshop-finish-state")).toHaveText("Hazır");
  const image = await page.request.get((await photo.getAttribute("src"))!, { headers: { Accept: "image/*" } });
  expect(image.status()).toBe(200);
  expect(image.headers()["content-type"]).toContain("image/");
  expect(callPosts).toBe(2);

  expect(offOrigin).toEqual([]);
});
