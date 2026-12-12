import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { FinishPanel } from "@/components/workshop/FinishPanel";
import { ERROR_MESSAGES, tr } from "@/lib/i18n/tr";
import type { StageSnapshot, WorkshopFinish, WorkshopFinishOptions } from "@/lib/workshop/types";
import { renderWithClient } from "@/test/render";

// Phase 7b D11/D12: "Stüdyo fotoğrafı". The stage's snapshot is a mocked
// function (its own test covers the frame); the requests go through a
// mocked fetch. Nothing is posted without the owner's click.

const copy = tr.workshop.finish;
const WS = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const BUILD = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const IMAGE = "ffffffff-ffff-4fff-8fff-ffffffffffff";
const CARD = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";

const options: WorkshopFinishOptions = {
  local: true,
  any: false,
  styles: ["studio", "miniature"],
  sizes: ["512x512", "1024x1024"],
  default_size: "1024x1024",
  note_max_chars: 300,
  background: "#8a8f98",
};

function finish(overrides: Partial<WorkshopFinish> = {}): WorkshopFinish {
  return {
    id: "11111111-1111-4111-8111-111111111111",
    build: BUILD,
    version: 2,
    style: "studio",
    size: "1024x1024",
    provider_class: "local",
    created_at: "2026-12-12T10:00:00Z",
    approval_request: CARD,
    state: "pending",
    outcome: "",
    image_id: null,
    image_trashed: false,
    cost: null,
    ...overrides,
  };
}

let fetchMock: ReturnType<typeof vi.fn>;
let listed: WorkshopFinish[];

beforeEach(() => {
  listed = [];
  fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      return new Response(JSON.stringify({ finish: finish() }), { status: 201 });
    }
    expect(url).toBe(`/api/workshop/builds/${BUILD}/finishes`);
    return new Response(JSON.stringify({ build: BUILD, finishes: listed, options }), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => vi.unstubAllGlobals());

function posts() {
  return fetchMock.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === "POST");
}

function panel(snapshot: StageSnapshot | null, extra: Partial<Parameters<typeof FinishPanel>[0]> = {}) {
  const snapshotRef = { current: snapshot };
  renderWithClient(
    <FinishPanel
      workspaceId={WS}
      buildId={BUILD}
      versionNumber={2}
      options={options}
      snapshotRef={snapshotRef}
      stageReady
      {...extra}
    />,
  );
  return snapshotRef;
}

describe("FinishPanel", () => {
  it("never posts or snapshots without a click", async () => {
    const snapshot = vi.fn<StageSnapshot>();
    panel(snapshot);
    await userEvent.type(screen.getByTestId("workshop-finish-note"), "Ahşap masada");
    await userEvent.click(screen.getByLabelText(copy.styles.miniature!));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(snapshot).not.toHaveBeenCalled();
    expect(posts()).toHaveLength(0);
  });

  it("on the click: one snapshot on the solid background, then one multipart post", async () => {
    const image = new File(["png"], "snapshot.png", { type: "image/png" });
    const snapshot = vi.fn<StageSnapshot>(async () => image);
    panel(snapshot);
    await userEvent.type(screen.getByTestId("workshop-finish-note"), "  Ahşap masada ");
    await userEvent.click(screen.getByLabelText(copy.styles.miniature!));
    await userEvent.selectOptions(screen.getByLabelText(copy.size), "512x512");
    await userEvent.click(screen.getByRole("button", { name: copy.request }));
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(snapshot).toHaveBeenCalledTimes(1);
    expect(snapshot).toHaveBeenCalledWith("#8a8f98");
    const [url, init] = posts()[0] as [string, RequestInit];
    expect(url).toBe(`/api/workshop/builds/${BUILD}/versions/2/finish?workspace=${WS}`);
    const form = init.body as FormData;
    expect(form.get("snapshot")).toBeInstanceOf(File);
    expect(form.get("style")).toBe("miniature");
    expect(form.get("note")).toBe("Ahşap masada");
    expect(form.get("size")).toBe("512x512");
    expect(form.get("provider_class")).toBe("local");
    expect(await screen.findByText(copy.requested)).toBeInTheDocument();
  });

  it("a failed snapshot posts nothing", async () => {
    const snapshot = vi.fn<StageSnapshot>(async () => {
      throw new Error("lost");
    });
    panel(snapshot);
    await userEvent.click(screen.getByRole("button", { name: copy.request }));
    expect(await screen.findByRole("alert")).toHaveTextContent(copy.snapshotFailed);
    expect(posts()).toHaveLength(0);
  });

  it("without a stage the button is disabled", () => {
    panel(null, { stageReady: false });
    expect(screen.getByRole("button", { name: copy.request })).toBeDisabled();
    expect(screen.getByText(copy.noStage)).toBeInTheDocument();
  });

  it("without a reference-capable row it says so and offers no button", () => {
    panel(vi.fn(), { options: { ...options, local: false, any: false } });
    expect(screen.getByTestId("workshop-finish-unavailable")).toHaveTextContent(copy.unavailable);
    expect(screen.queryByRole("button", { name: copy.request })).toBeNull();
  });

  it("a cloud request needs a cloud row", async () => {
    panel(vi.fn());
    await userEvent.click(screen.getByRole("switch", { name: copy.cloud }));
    expect(screen.getByRole("button", { name: copy.request })).toBeDisabled();
  });

  it("shows the backend's refusal", async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) =>
      init?.method === "POST"
        ? new Response(JSON.stringify({ code: "workshop_finish_pending", detail: "x" }), { status: 409 })
        : new Response(JSON.stringify({ build: BUILD, finishes: [], options }), { status: 200 }),
    );
    panel(vi.fn<StageSnapshot>(async () => new File(["png"], "s.png", { type: "image/png" })));
    await userEvent.click(screen.getByRole("button", { name: copy.request }));
    expect(await screen.findByRole("alert")).toHaveTextContent(ERROR_MESSAGES.workshop_finish_pending.message);
  });

  it("lists finishes: a card link while pending, the photograph when done", async () => {
    listed = [
      finish({ id: "22222222-2222-4222-8222-222222222222", state: "done", image_id: IMAGE, version: 1 }),
      finish(),
    ];
    panel(vi.fn());
    const items = await screen.findAllByTestId("workshop-finish-item");
    expect(items).toHaveLength(2);
    const photo = within(items[0]!).getByTestId("workshop-finish-photo");
    expect(photo.getAttribute("src")).toBe(`/api/media/images/${IMAGE}`);
    expect(within(items[1]!).getByRole("link", { name: copy.openCard })).toHaveAttribute("href", "/approvals");
    expect(within(items[1]!).getByTestId("workshop-finish-state")).toHaveTextContent(copy.states.pending!);
  });

  it("a purged photograph and a stale card have their own labels, no photo and no failure", async () => {
    listed = [
      finish({ id: "33333333-3333-4333-8333-333333333333", state: "image_gone", cost: "0.04" }),
      finish({ id: "44444444-4444-4444-8444-444444444444", state: "stale" }),
    ];
    panel(vi.fn());
    const items = await screen.findAllByTestId("workshop-finish-item");
    expect(within(items[0]!).getByTestId("workshop-finish-state")).toHaveTextContent(copy.states.image_gone!);
    expect(within(items[1]!).getByTestId("workshop-finish-state")).toHaveTextContent(copy.states.stale!);
    for (const item of items) {
      expect(within(item).queryByTestId("workshop-finish-photo")).toBeNull();
      expect(within(item).getByTestId("workshop-finish-state")).not.toHaveTextContent(copy.states.failed!);
    }
  });
});
