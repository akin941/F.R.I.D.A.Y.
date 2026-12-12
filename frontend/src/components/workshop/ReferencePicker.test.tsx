import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ReferencePicker } from "@/components/workshop/ReferencePicker";
import { ERROR_MESSAGES, tr } from "@/lib/i18n/tr";
import type { WorkshopReference } from "@/lib/workshop/types";

// Phase 7b D12: "Görsel ekle". The encoder is mocked (its own test covers
// the canvas work); the upload goes through a mocked fetch.

const encode = vi.hoisted(() => ({ encodeImage: vi.fn() }));
vi.mock("@/lib/workshop/encode-image", async (original) => ({
  ...(await original<typeof import("@/lib/workshop/encode-image")>()),
  encodeImage: encode.encodeImage,
}));

const copy = tr.workshop.picture;
const WS = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const REF = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";

const stored: WorkshopReference = {
  id: REF,
  content_type: "image/jpeg",
  width: 2048,
  height: 1536,
  size: 1000,
  sha256: "0".repeat(64),
  source: "upload",
  provider_class: "local",
  build: null,
  created_at: "2026-12-12T10:00:00Z",
  deleted_at: null,
  image_url: `/api/workshop/references/${REF}/image`,
};

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn(async () => new Response(JSON.stringify({ reference: stored }), { status: 201 }));
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  encode.encodeImage.mockReset();
});

describe("ReferencePicker", () => {
  it("re-encodes, uploads FormData (local by default) and reports the picture", async () => {
    const blob = new File(["jpeg"], "out.jpg", { type: "image/jpeg" });
    encode.encodeImage.mockResolvedValue({ blob, type: "image/jpeg", width: 2048, height: 1536 });
    const onChange = vi.fn();
    render(<ReferencePicker workspaceId={WS} value={null} onChange={onChange} vision={{ local: true, any: true }} />);
    const file = new File(["raw"], "IMG_1.jpg", { type: "image/jpeg" });
    await userEvent.upload(screen.getByTestId("workshop-reference-input"), file);
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(stored));
    expect(encode.encodeImage).toHaveBeenCalledWith(file);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(`/api/workshop/references?workspace=${WS}`);
    const form = init.body as FormData;
    expect(form).toBeInstanceOf(FormData);
    expect(form.get("provider_class")).toBe("local");
    expect((form.get("image") as File).name).toBe("reference.jpg");
  });

  it("sends the cloud opt-in only when the owner turns it on", async () => {
    encode.encodeImage.mockResolvedValue({
      blob: new File(["png"], "out.png", { type: "image/png" }),
      type: "image/png",
      width: 10,
      height: 10,
    });
    render(<ReferencePicker workspaceId={WS} value={null} onChange={vi.fn()} vision={{ local: true, any: true }} />);
    const toggle = screen.getByRole("switch", { name: copy.cloud });
    expect(toggle).not.toBeChecked();
    await userEvent.click(toggle);
    await userEvent.upload(
      screen.getByTestId("workshop-reference-input"),
      new File(["raw"], "plan.png", { type: "image/png" }),
    );
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const form = (fetchMock.mock.calls[0] as [string, RequestInit])[1].body as FormData;
    expect(form.get("provider_class")).toBe("any");
    expect((form.get("image") as File).name).toBe("reference.png");
  });

  it("shows the fixed message for an undecodable picture (HEIC) and uploads nothing", async () => {
    const { UndecodableImageError } = await import("@/lib/workshop/encode-image");
    encode.encodeImage.mockRejectedValue(new UndecodableImageError());
    const onChange = vi.fn();
    render(<ReferencePicker workspaceId={WS} value={null} onChange={onChange} vision={{ local: true, any: true }} />);
    await userEvent.upload(
      screen.getByTestId("workshop-reference-input"),
      new File(["heic"], "IMG.HEIC", { type: "image/jpeg" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(copy.undecodable);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("shows the backend's refusal by code", async () => {
    encode.encodeImage.mockResolvedValue({ blob: new File(["j"], "out.jpg"), type: "image/jpeg", width: 1, height: 1 });
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ code: "workshop_reference_daily_cap", detail: "cap" }), { status: 429 }),
    );
    render(<ReferencePicker workspaceId={WS} value={null} onChange={vi.fn()} vision={{ local: true, any: true }} />);
    await userEvent.upload(
      screen.getByTestId("workshop-reference-input"),
      new File(["raw"], "a.jpg", { type: "image/jpeg" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(ERROR_MESSAGES.workshop_reference_daily_cap.message);
  });

  it("shows the thumbnail as an <img> of the BFF route, never a data or object URL", () => {
    render(<ReferencePicker workspaceId={WS} value={stored} onChange={vi.fn()} />);
    const img = screen.getByTestId("workshop-reference-thumbnail") as HTMLImageElement;
    expect(img.getAttribute("src")).toBe(`/api/workshop/references/${REF}/image`);
    expect(img.getAttribute("src")).not.toMatch(/^(data|blob):/);
    expect(screen.getByTestId("workshop-reference-class")).toHaveTextContent(copy.localOnly);
  });

  it("'Görseli çıkar' clears the picture and trashes the unused upload", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ reference: stored }), { status: 200 }));
    const onChange = vi.fn();
    render(<ReferencePicker workspaceId={WS} value={stored} onChange={onChange} />);
    await userEvent.click(screen.getByRole("button", { name: copy.remove }));
    expect(onChange).toHaveBeenCalledWith(null);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(`/api/workshop/references/${REF}/trash?workspace=${WS}`);
    expect(init.method).toBe("POST");
    expect(screen.getByTestId("workshop-reference-status")).toHaveTextContent(copy.removed);
  });

  it("does not trash a picture a build already owns", async () => {
    render(<ReferencePicker workspaceId={WS} value={{ ...stored, build: WS }} onChange={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: copy.remove }));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("keeps the file input out of the tab order; the button is the one control", async () => {
    encode.encodeImage.mockResolvedValue({ blob: new File(["j"], "out.jpg"), type: "image/jpeg", width: 1, height: 1 });
    render(<ReferencePicker workspaceId={WS} value={null} onChange={vi.fn()} vision={{ local: true, any: true }} />);
    const input = screen.getByTestId("workshop-reference-input");
    expect(input).toHaveAttribute("tabindex", "-1");
    expect(input).toHaveAttribute("aria-hidden", "true");
    const status = screen.getByTestId("workshop-reference-status");
    expect(status).toHaveAttribute("aria-live", "polite");
    await userEvent.upload(input, new File(["raw"], "a.jpg", { type: "image/jpeg" }));
    await waitFor(() => expect(status).toHaveTextContent(copy.added));
  });

  it("is disabled with a reason when no model can see pictures", () => {
    render(<ReferencePicker workspaceId={WS} value={null} onChange={vi.fn()} vision={{ local: false, any: false }} />);
    expect(screen.getByRole("button", { name: copy.add })).toBeDisabled();
    expect(screen.getByText(copy.noVision)).toBeInTheDocument();
  });

  it("explains a missing local vision model while the opt-in is off", () => {
    render(<ReferencePicker workspaceId={WS} value={null} onChange={vi.fn()} vision={{ local: false, any: true }} />);
    expect(screen.getByText(copy.noLocalVision)).toBeInTheDocument();
  });
});
