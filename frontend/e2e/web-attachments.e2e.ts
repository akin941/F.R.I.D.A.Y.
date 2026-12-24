import { test, expect, type Request } from "@playwright/test";
import { onePagePdf } from "./pdf";
import { sketchWithText } from "./png";
import { enroll } from "./voice-helpers";

/**
 * Phase 22: files in the chat, in the browser against a dev backend
 * with the fake provider (AI_FAKE_PROVIDER=true; the fake chat row sees
 * pictures and may read personal data -- no real model is ever reached).
 *
 * A picture with a `tEXt` chunk and a `.md` file -> chips, consent off, the
 * privacy notice -> the first local send asks, "Yeni sohbette sor" in focus
 * -> "Devam et" -> the fake's answer about a picture -> the files on the
 * stored message after a reload, the served picture without its metadata ->
 * the note saved to the knowledge base, private, then deleted from the
 * message ->
 * a second message without files -> the picture attached again from the old
 * message -> a PDF with its page count and a broken one -> a pasted picture,
 * removed into the trash and restored there. Every browser request stays on
 * the app's own origin.
 *
 * The file sorts after smoke.e2e.ts on purpose: that one needs a pristine
 * workspace, and this one leaves a conversation and a private knowledge
 * document behind. A CI retry meets what the first attempt left, so names and
 * text that must be new carry `RUN`.
 */

const CANARY = "CANARY-E2E GPS 41.0082N 28.9784E";
const RUN = Date.now().toString(36);
const PICTURE_REPLY = "Bu, sahte adaptörün bir görsel hakkındaki örnek yanıtıdır.";

test("a picture and a note in the chat, kept local after the owner's answer", async ({ page, baseURL }) => {
  test.setTimeout(180_000);
  const offOrigin: string[] = [];
  const origin = new URL(baseURL!).origin;
  page.on("request", (request: Request) => {
    const url = new URL(request.url());
    if (!["http:", "https:", "ws:", "wss:"].includes(url.protocol)) return;
    if (url.origin !== origin && !["localhost", "127.0.0.1"].includes(url.hostname)) {
      offOrigin.push(url.origin);
    }
  });
  const sends: Record<string, unknown>[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && /\/api\/conversations\/[^/]+\/messages$/.test(request.url())) {
      sends.push(request.postDataJSON() as Record<string, unknown>);
    }
  });

  await enroll(page, "e2e attachments browser");
  // The server-rendered button is there before React handles it.
  const composer = page.getByPlaceholder("Friday'ye yaz…");
  await expect(async () => {
    await page.getByRole("button", { name: "Yeni sohbet" }).click({ timeout: 2_000 });
    await expect(composer).toBeEnabled({ timeout: 5_000 });
  }).toPass({ timeout: 30_000 });

  // 1. Two files: uploaded at once, consent off, the notice.
  await expect(page.getByRole("button", { name: /^Dosya ekle/ })).toBeVisible({ timeout: 15_000 });
  const uploads: number[] = [];
  page.on("response", (response) => {
    if (response.request().method() === "POST" && response.url().includes("/api/attachments?")) {
      uploads.push(response.status());
    }
  });
  const input = page.getByTestId("attachment-input");
  await input.setInputFiles([
    { name: "çizim.png", mimeType: "image/png", buffer: sketchWithText(CANARY) },
    // What a browser sends for a type it does not know.
    { name: "not.md", mimeType: "", buffer: Buffer.from(`# Çizim notu ${RUN}\n\nKutu 12 cm.\n`) },
  ]);
  await expect(page.locator('[data-testid="attachment-chip"][data-state="ready"]')).toHaveCount(2, {
    timeout: 20_000,
  });
  expect(uploads).toEqual([201, 201]);
  const consent = page.getByRole("switch");
  await expect(consent).toHaveCount(2);
  await expect(consent.first()).not.toBeChecked();
  await expect(consent.last()).not.toBeChecked();
  await expect(page.getByTestId("attachment-notices")).toContainText("kalıcı olarak özel");

  // 2. The server asks first; nothing is stored; the safe choice has focus.
  await composer.fill("Bu çizimde ne var?");
  await page.getByRole("button", { name: "Gönder" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText("Bu işlem geri alınamaz.", { timeout: 15_000 });
  await expect(dialog.getByRole("button", { name: "Yeni sohbette sor" })).toBeFocused();
  await dialog.getByRole("button", { name: "Devam et" }).click();

  // 3. The fake's answer about a picture; the answer to the question was sent once.
  await expect(page.getByText(PICTURE_REPLY)).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Gönder" })).toBeVisible();
  await expect(page.getByTestId("personal-data-notice")).toBeVisible();
  expect(sends).toHaveLength(2);
  expect(sends[0]).not.toHaveProperty("acknowledge_private");
  expect(sends[1]).toEqual({ ...sends[0], acknowledge_private: true });
  await expect(page.getByTestId("attachment-chip")).toHaveCount(0);

  // 4. The stored message: both files, and a picture without its metadata.
  await page.reload();
  const message = page.getByTestId("message-attachments");
  await expect(async () => {
    if (!(await message.isVisible())) {
      await page.getByTestId("conversation-column").getByRole("button", { name: "Adsız sohbet" }).first().click({ timeout: 2_000 });
    }
    await expect(message).toBeVisible({ timeout: 5_000 });
  }).toPass({ timeout: 30_000 });
  await expect(message).toContainText("çizim.png");
  await expect(message).toContainText("not.md");
  const picture = message.getByRole("img", { name: /çizim\.png/ });
  await expect.poll(() => picture.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(96);
  const served = await page.evaluate(async (src) => {
    const response = await fetch(src);
    return { type: response.headers.get("content-type"), text: await response.text() };
  }, (await picture.getAttribute("src"))!);
  expect(served.type).toBe("image/png");
  expect(served.text).not.toContain("CANARY");

  // 4b. The note into the knowledge base: private unless chosen otherwise.
  await message.getByRole("button", { name: "Bilgi tabanına ekle: not.md" }).click();
  const save = page.getByRole("dialog", { name: "Bilgi tabanına ekle" });
  await expect(save.getByRole("radio", { name: "Özel" })).toBeChecked();
  const saving = page.waitForRequest((request) => request.url().includes("/to-knowledge?"));
  await save.getByRole("button", { name: "Ekle", exact: true }).click();
  expect((await saving).postDataJSON()).toEqual({
    title: "not.md",
    sensitivity: "private",
    confirm_cloud: false,
  });
  await expect(save).toContainText("Bilgi tabanına eklendi.", { timeout: 15_000 });
  await save.getByRole("button", { name: "Kapat" }).first().click();
  await expect(save).toHaveCount(0);

  // 4c. "Sil" on the sent note: asked first, then the card says where it is.
  const note = message.getByTestId("message-attachment").filter({ hasText: "not.md" });
  await note.getByRole("button", { name: "Sil: not.md" }).click();
  const confirm = page.getByRole("alertdialog");
  await expect(confirm).toContainText("oradaki kopya kalır");
  const deleting = page.waitForResponse((response) => response.request().method() === "DELETE");
  await confirm.getByRole("button", { name: "Çöp kutusuna taşı" }).click();
  expect((await deleting).status()).toBe(204);
  await expect(confirm).toHaveCount(0);
  await expect(note).toContainText("Ek çöp kutusunda");
  await expect(note.getByRole("button")).toHaveCount(0);

  // 5. A follow-up without files is an ordinary turn: no question, no files.
  await composer.fill("Teşekkürler");
  await page.getByRole("button", { name: "Gönder" }).click();
  await expect.poll(() => sends.length).toBe(3);
  expect(Object.keys(sends[2]!).sort()).toEqual(["client_local_date", "content"]);
  await expect(page.getByTestId("assistant-message")).toHaveCount(2, { timeout: 15_000 });
  await expect(page.getByRole("button", { name: "Gönder" })).toBeVisible();

  // 5b. The picture again: the same stored file, consent off, and no question,
  // because the conversation is already private.
  await message.getByRole("button", { name: "Tekrar ekle: çizim.png" }).click();
  await expect(page.locator('[data-testid="attachment-chip"][data-state="ready"]')).toHaveCount(1);
  await expect(consent).not.toBeChecked();
  await composer.fill("Kutu hangi renkte?");
  await page.getByRole("button", { name: "Gönder" }).click();
  await expect(page.getByText(PICTURE_REPLY)).toHaveCount(2, { timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Gönder" })).toBeVisible();
  expect(sends).toHaveLength(4);
  const [firstPicture] = sends[0]!.attachments as { id: string }[];
  expect(sends[3]!.attachments).toEqual([{ id: firstPicture!.id, cloud_allowed: false }]);
  expect(uploads).toEqual([201, 201]);
  await expect(page.getByTestId("attachment-chip")).toHaveCount(0);

  // 6. PDF (on by default): the pages on the chip; a broken one says so.
  await input.setInputFiles([
    { name: "fatura.pdf", mimeType: "application/pdf", buffer: onePagePdf("Friday PDF check") },
    { name: "bozuk.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.7 broken") },
  ]);
  const chips = page.getByTestId("attachment-chip");
  await expect(chips.first()).toContainText("1 sayfa", { timeout: 45_000 });
  await expect(chips.last()).toContainText("Bu PDF okunamadı", { timeout: 45_000 });
  expect(uploads).toEqual([201, 201, 201, 400]);

  // 7. A pasted picture is uploaded like a picked one. "Kaldır" moves the file
  // no message used to the trash, and the trash gives it back.
  const pasted = `pano-${RUN}.png`;
  await composer.evaluate(
    (element, { name, base64 }) => {
      const bytes = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
      const clipboardData = new DataTransfer();
      clipboardData.items.add(new File([bytes], name, { type: "image/png" }));
      element.dispatchEvent(
        new ClipboardEvent("paste", { clipboardData, bubbles: true, cancelable: true }),
      );
    },
    { name: pasted, base64: sketchWithText(CANARY).toString("base64") },
  );
  await expect(chips.filter({ hasText: pasted })).toHaveAttribute("data-state", "ready", {
    timeout: 20_000,
  });
  expect(uploads).toEqual([201, 201, 201, 400, 201]);
  const trashing = page.waitForResponse((response) => response.request().method() === "DELETE");
  await page.getByRole("button", { name: `Kaldır: ${pasted}` }).click();
  expect((await trashing).status()).toBe(204);
  await expect(chips).toHaveCount(2);

  await page.goto("/trash");
  const row = page.getByTestId(/^trash-attachment-/).filter({ hasText: pasted });
  await expect(row).toBeVisible({ timeout: 15_000 });
  const restoring = page.waitForResponse((response) => /\/restore\?/.test(response.url()));
  await row.getByRole("button", { name: "Geri yükle" }).click();
  expect((await restoring).status()).toBe(200);
  await expect(row).toHaveCount(0);

  expect(offOrigin).toEqual([]);
});
