import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MediaView } from "@/components/media/MediaView";
import { calledWith, cancelDialog, confirmInDialog, findConfirmDialog } from "@/test/confirm";
import { renderWithClient } from "@/test/render";
import type { ApiGeneratedImage, ApiImageOptions } from "@/types/api";

const workspace = vi.hoisted(() => ({
  current: { id: "w1", name: "Kişisel", type: "personal", role: "owner" } as {
    id: string;
    name: string;
    type: string;
    role: string;
  },
}));
vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({ activeWorkspace: workspace.current }),
}));

const IMG = "11111111-1111-1111-1111-111111111111";
const PROMPT = "Ay ışığında <b>bir</b> kedi";

function image(overrides: Partial<ApiGeneratedImage> = {}): ApiGeneratedImage {
  return {
    id: IMG,
    created_at: "2026-12-01T10:00:00Z",
    width: 1024,
    height: 768,
    size: 120_000,
    content_type: "image/png",
    provider: "image-local",
    cost: "0.000000",
    kept: false,
    deleted_at: null,
    expires_at: "2027-03-01T10:00:00Z",
    purge_at: null,
    prompt: PROMPT,
    approval_request_id: null,
    ...overrides,
  };
}

function options(overrides: Partial<ApiImageOptions> = {}): ApiImageOptions {
  return {
    sizes: ["512x512", "1024x1024", "1024x1536", "1536x1024"],
    default_size: "1024x1024",
    provider_classes: ["local"],
    local_available: true,
    max_prompt_chars: 1000,
    budget: { monthly_limit_usd: "3", daily_limit_usd: "0.5", spent_month_usd: "0", left_month_usd: "3.000000" },
    storage: { used_bytes: 120_000, max_bytes: 536_870_912 },
    images_today: 0,
    max_per_day: 20,
    ...overrides,
  };
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const list = (images: ApiGeneratedImage[]) =>
  json({
    images,
    storage: { used_bytes: 1_572_864, max_bytes: 536_870_912 },
    retention_days: 90,
    trash_retention_days: 30,
  });

function stub({
  live = [] as ApiGeneratedImage[],
  trashed = [] as ApiGeneratedImage[],
  opts = options(),
  extra = (() => undefined) as (url: string, init?: RequestInit) => Response | undefined,
} = {}) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const handled = extra(url, init);
    if (handled) return handled;
    if (url === "/api/media/images?workspace=w1") return list(live);
    if (url === "/api/media/images?workspace=w1&trashed=1") return list(trashed);
    if (url === "/api/media/options?workspace=w1") return json(opts);
    throw new Error(`Unexpected fetch ${init?.method ?? "GET"} ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const bodyOf = (fetchMock: ReturnType<typeof stub>, url: string) =>
  JSON.parse(fetchMock.mock.calls.find(([u, init]) => u === url && init?.method === "POST")![1]!.body as string);

describe("MediaView", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    workspace.current = { id: "w1", name: "Kişisel", type: "personal", role: "owner" };
  });

  it("shows the empty state and the storage used", async () => {
    stub();
    renderWithClient(<MediaView />);
    expect(await screen.findByText("Henüz görsel yok")).toBeInTheDocument();
    expect(screen.getByTestId("media-storage")).toHaveTextContent("Depolama: 1,5 MB / 512 MB");
  });

  it("shows an image tile with its details, the prompt as plain text, and an open link", async () => {
    stub({ live: [image()] });
    renderWithClient(<MediaView />);
    const tile = await screen.findByTestId(`media-image-${IMG}`);
    const img = within(tile).getByRole("img");
    expect(img).toHaveAttribute("src", `/api/media/images/${IMG}`);
    expect(img).toHaveAttribute("alt", `Üretilen görsel: ${PROMPT}`);
    expect(within(tile).getByText(PROMPT)).toBeInTheDocument();
    expect(tile.querySelector("b")).toBeNull();
    expect(tile).toHaveTextContent("1024×768");
    expect(tile).toHaveTextContent("image-local");
    expect(tile).toHaveTextContent("Maliyet: $0.00");
    const open = within(tile).getByRole("link", { name: `Görseli yeni sekmede aç: ${PROMPT}` });
    expect(open).toHaveAttribute("href", `/api/media/images/${IMG}`);
    expect(open).toHaveAttribute("target", "_blank");
  });

  it("toggles keep", async () => {
    const fetchMock = stub({
      live: [image()],
      extra: (url) => (url === `/api/media/images/${IMG}/keep` ? json(image({ kept: true, expires_at: null })) : undefined),
    });
    renderWithClient(<MediaView />);
    const tile = await screen.findByTestId(`media-image-${IMG}`);
    const keep = within(tile).getByRole("checkbox", { name: "Sakla" });
    expect(keep).not.toBeChecked();
    await userEvent.click(keep);
    await waitFor(() => expect(keep).toBeChecked());
    expect(bodyOf(fetchMock, `/api/media/images/${IMG}/keep`)).toEqual({ kept: true });
    expect(within(tile).queryByText(/Çöp kutusuna taşınacak/)).toBeNull();
  });

  it("moves an image to the trash only after a confirmation naming it", async () => {
    const fetchMock = stub({
      live: [image()],
      extra: (url) =>
        url === `/api/media/images/${IMG}/trash` ? json(image({ deleted_at: "2026-12-06T00:00:00Z" })) : undefined,
    });
    renderWithClient(<MediaView />);
    const tile = await screen.findByTestId(`media-image-${IMG}`);
    await userEvent.click(within(tile).getByRole("button", { name: "Çöp kutusuna taşı" }));
    const dialog = await findConfirmDialog();
    expect(dialog).toHaveTextContent(PROMPT);
    expect(dialog).toHaveTextContent("30 gün boyunca geri yüklenebilir");
    await cancelDialog();
    expect(calledWith(fetchMock, "POST", `/api/media/images/${IMG}/trash`)).toBe(false);
    await userEvent.click(within(tile).getByRole("button", { name: "Çöp kutusuna taşı" }));
    await confirmInDialog("Çöp kutusuna taşı");
    await waitFor(() => expect(screen.getByText("Henüz görsel yok")).toBeInTheDocument());
    expect(calledWith(fetchMock, "POST", `/api/media/images/${IMG}/trash`)).toBe(true);
  });

  it("lists the trash, restores, and requests a gated purge", async () => {
    const trashedImage = image({
      deleted_at: "2026-12-05T00:00:00Z",
      expires_at: null,
      purge_at: "2027-01-04T00:00:00Z",
    });
    const fetchMock = stub({
      trashed: [trashedImage],
      extra: (url, init) => {
        if (url === `/api/media/images/${IMG}/restore`) return json(image());
        if (url === "/api/approvals/requests" && init?.method === "POST") {
          return json({ id: "pr1", workspace: "w1", tool_name: "purge_trash", status: "pending" }, 201);
        }
        return undefined;
      },
    });
    renderWithClient(<MediaView />);
    await screen.findByText("Henüz görsel yok");
    await userEvent.click(screen.getByRole("button", { name: "Çöp kutusu" }));
    const tile = await screen.findByTestId(`media-image-${IMG}`);
    expect(tile).toHaveTextContent("Kalıcı silinme:");
    expect(screen.queryByTestId("new-image-form")).toBeNull();

    await userEvent.click(within(tile).getByRole("button", { name: "Kalıcı olarak sil" }));
    expect(await findConfirmDialog()).toHaveTextContent("Onaylar sayfasında");
    await confirmInDialog("Onay isteği oluştur");
    expect(await screen.findByRole("link", { name: "Onay isteğini aç" })).toHaveAttribute("href", "/approvals/pr1");
    expect(bodyOf(fetchMock, "/api/approvals/requests")).toEqual({
      workspace: "w1",
      tool_name: "purge_trash",
      payload: { image_ids: [IMG] },
    });
    // Still in the trash until the decision; nothing was deleted directly.
    expect(screen.getByTestId(`media-image-${IMG}`)).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false);

    await userEvent.click(within(tile).getByRole("button", { name: "Geri yükle" }));
    await waitFor(() => expect(screen.getByText("Çöp kutusunda görsel yok.")).toBeInTheDocument());
    expect(calledWith(fetchMock, "POST", `/api/media/images/${IMG}/restore`)).toBe(true);
  });

  it("shows a load error", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "x", reason: "owner_required" }, 403)));
    renderWithClient(<MediaView />);
    expect(await screen.findByText("Görseller yüklenemedi.")).toBeInTheDocument();
  });

  it("is personal-workspace only", () => {
    workspace.current = { id: "w2", name: "Acme", type: "company", role: "owner" };
    const fetchMock = stub();
    renderWithClient(<MediaView />);
    expect(screen.getByText("Görseller yalnızca kişisel çalışma alanında kullanılabilir.")).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("NewImageForm", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("hides the provider class without a cloud row and creates an image_generate card", async () => {
    const fetchMock = stub({
      extra: (url, init) =>
        url === "/api/approvals/requests" && init?.method === "POST"
          ? json({ id: "ig1", workspace: "w1", tool_name: "image_generate", status: "pending" }, 201)
          : undefined,
    });
    renderWithClient(<MediaView />);
    const form = await screen.findByTestId("new-image-form");
    expect(within(form).queryByLabelText("Nerede üretilsin?")).toBeNull();
    const submit = within(form).getByRole("button", { name: "Onay isteği oluştur" });
    expect(submit).toBeDisabled();
    await userEvent.type(within(form).getByLabelText("Ne çizilsin?"), "Bir kedi");
    await userEvent.selectOptions(within(form).getByLabelText("Boyut"), "1536x1024");
    await userEvent.click(submit);
    expect(await within(form).findByRole("link", { name: "Onay isteğini aç" })).toHaveAttribute(
      "href",
      "/approvals/ig1",
    );
    expect(bodyOf(fetchMock, "/api/approvals/requests")).toEqual({
      workspace: "w1",
      tool_name: "image_generate",
      payload: { arguments: { prompt: "Bir kedi", size: "1536x1024", provider_class: "local" } },
    });
  });

  it("offers the cloud class when the options include it", async () => {
    const fetchMock = stub({
      opts: options({ provider_classes: ["local", "any"] }),
      extra: (url, init) =>
        url === "/api/approvals/requests" && init?.method === "POST"
          ? json({ id: "ig2", workspace: "w1", tool_name: "image_generate", status: "pending" }, 201)
          : undefined,
    });
    renderWithClient(<MediaView />);
    const form = await screen.findByTestId("new-image-form");
    const select = within(form).getByLabelText("Nerede üretilsin?");
    expect(within(select).getByRole("option", { name: "Yalnızca yerel" })).toBeInTheDocument();
    await userEvent.selectOptions(select, "any");
    expect(within(select).getByRole("option", { name: "Bulut dahil (OpenRouter)" })).toBeInTheDocument();
    await userEvent.type(within(form).getByLabelText("Ne çizilsin?"), "Deniz");
    await userEvent.click(within(form).getByRole("button", { name: "Onay isteği oluştur" }));
    await within(form).findByRole("link", { name: "Onay isteğini aç" });
    expect(bodyOf(fetchMock, "/api/approvals/requests").payload.arguments.provider_class).toBe("any");
  });

  it("shows the owner step and disables the form when no image server is configured", async () => {
    stub({ opts: options({ local_available: false, provider_classes: ["local"] }) });
    renderWithClient(<MediaView />);
    const form = await screen.findByTestId("new-image-form");
    expect(within(form).getByTestId("image-not-configured")).toHaveTextContent(
      "docs/runbooks/providers-media-images.md",
    );
    expect(within(form).getByLabelText("Ne çizilsin?")).toBeDisabled();
    expect(within(form).getByRole("button", { name: "Onay isteği oluştur" })).toBeDisabled();
  });
});
