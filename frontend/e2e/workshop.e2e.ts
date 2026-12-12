import { test, expect, type Request } from "@playwright/test";
import { enroll } from "./voice-helpers";

/**
 * Phase 7 closeout: /workshop in the browser against the dev stack with the
 * fake provider (AI_FAKE_PROVIDER=true -- the FakeAdapter answers the
 * `workshop.*` purposes with a fixed valid spec, patch and intent; no real
 * model is ever reached) and the pack on (WORKSHOP_ENABLED=true; CI's e2e
 * job sets both). The owner types -> build (v1) -> `auto` again is
 * classified as a change (v2) -> revert to v1 (v3, no model call) -> shelf
 * -> STL and JSON downloads -> trash -> restore. Every browser request
 * stays on the app's own origin.
 *
 * Headless Chromium may have no WebGL: the stage then says so and the part
 * list (the stage's text equivalent) is what this test reads.
 */

const BUILD_REPLY = "Sahte saat mekanizması";

test("a Workshop build, a change, a revert, the shelf, downloads, trash and restore", async ({ page, baseURL }) => {
  test.setTimeout(120_000);
  const offOrigin: string[] = [];
  const origin = new URL(baseURL!).origin;
  page.on("request", (request: Request) => {
    const url = new URL(request.url());
    if (!["http:", "https:", "ws:", "wss:"].includes(url.protocol)) return;
    if (url.origin !== origin && url.hostname !== "localhost" && url.hostname !== "127.0.0.1") {
      offOrigin.push(url.origin);
    }
  });

  await enroll(page, "e2e workshop browser");
  await page.goto("/workshop");
  await expect(page.getByRole("heading", { name: "Atölye", exact: true })).toBeVisible({ timeout: 15_000 });
  test.skip(
    await page.getByText("Atölye bu kurulumda kapalı.").isVisible(),
    "The Workshop pack is off on this stack: set WORKSHOP_ENABLED=true and restart.",
  );

  const prompt = page.getByLabel("Ne yapılsın ya da ne değişsin?");
  const send = page.getByRole("button", { name: "Gönder" });
  const live = page.getByTestId("workshop-live");

  // 1. A new build: `auto` with no open build skips classify.
  await prompt.fill("iki dişlili basit bir saat mekanizması");
  const posted = page.waitForResponse(
    (r) => new URL(r.url()).pathname === "/api/workshop/calls" && r.request().method() === "POST",
  );
  await send.click();
  const first = (await (await posted).json()) as { call: { id: string; build: string; kind: string } };
  expect(first.call.kind).toBe("build");
  const buildId = first.call.build;
  await expect(live).toHaveText("Sürüm 1 hazır.", { timeout: 30_000 });
  await expect(page.getByTestId("workshop-build-title")).toHaveText(BUILD_REPLY);
  const parts = page.getByTestId("workshop-part-list");
  await expect(parts.getByText("Taban plakası")).toBeVisible();
  await expect(parts.getByText("Akrep dişlisi")).toBeVisible();

  // 2. `auto` on an open build: classified as a change -> v2.
  await prompt.fill("dişliyi çelik yap");
  await send.click();
  await expect(live).toHaveText("Sürüm 2 hazır.", { timeout: 30_000 });
  await expect(parts.getByText("Çelik")).toBeVisible();

  // The receipt lists the build, the classify and the change call.
  const receipt = page.getByTestId("workshop-receipt");
  await expect(receipt).toBeVisible();
  await expect(receipt.getByText(/deneme/).first()).toBeVisible();

  // 3. Revert to v1: v3, and no `POST calls` for it.
  let callPosts = 0;
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/workshop/calls" && request.method() === "POST") callPosts += 1;
  });
  await page.getByRole("button", { name: "Sürüm 1'e dön" }).click();
  await expect(live).toHaveText("Sürüm 3 oluşturuldu.", { timeout: 15_000 });
  expect(callPosts).toBe(0);

  // 4. Save to the shelf.
  await page.getByRole("button", { name: "Rafa kaldır" }).click();
  await expect(page.getByRole("button", { name: "Raftan çıkar" }).first()).toBeVisible();

  // 5. The downloads: STL for a slicer and the JSON spec, through the BFF.
  const stlHref = await page.getByRole("link", { name: "Sürüm 3 STL dosyasını indir" }).getAttribute("href");
  const jsonHref = await page.getByRole("link", { name: "Sürüm 3 JSON tanımını indir" }).getAttribute("href");
  const stl = await page.request.get(stlHref!);
  expect(stl.status()).toBe(200);
  expect(stl.headers()["content-type"]).toContain("model/stl");
  const bytes = await stl.body();
  const triangles = bytes.readUInt32LE(80);
  expect(triangles).toBeGreaterThan(0);
  expect(bytes.length).toBe(84 + 50 * triangles);
  const json = await page.request.get(jsonHref!);
  expect(json.status()).toBe(200);
  expect(((await json.json()) as { title: string }).title).toBe(BUILD_REPLY);

  // 6. Trash (asks first), then restore from the trash tab.
  const row = page.getByTestId(`workshop-build-${buildId}`);
  await row.getByRole("button", { name: "Çöp kutusuna taşı" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Çöp kutusuna taşı" }).click();
  await expect(page.getByTestId("workshop-build-title")).toHaveCount(0);
  await page.getByRole("button", { name: "Çöp kutusu", exact: true }).click();
  const trashed = page.getByTestId(`workshop-build-${buildId}`);
  await trashed.getByRole("button", { name: "Geri yükle" }).click();
  await page.getByRole("button", { name: "Raf", exact: true }).click();
  await expect(page.getByTestId(`workshop-build-${buildId}`)).toBeVisible({ timeout: 10_000 });

  expect(offOrigin).toEqual([]);
});
