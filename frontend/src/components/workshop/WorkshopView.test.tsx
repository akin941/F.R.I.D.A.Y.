import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { callOutcomeMessage, WorkshopView } from "@/components/workshop/WorkshopView";
import { ERROR_MESSAGES, tr } from "@/lib/i18n/tr";
import { meshBody, tetra } from "@/lib/workshop/test-helpers";
import type {
  WorkshopBuild,
  WorkshopCall,
  WorkshopReceipt,
  WorkshopSpec,
  WorkshopStatus,
  WorkshopVersion,
} from "@/lib/workshop/types";
import { renderWithClient } from "@/test/render";

// Phase 7 D12: the /workshop page against a mocked BFF. The WebGL stage is
// replaced by a stub (jsdom has no WebGL); its geometry is covered by
// scene.test.ts and its guard by mesh.test.ts.

vi.mock("@/components/workshop/WorkshopStage", () => ({
  WorkshopStage: ({
    mesh,
    onSnapshotReady,
  }: {
    mesh: { parts: unknown[] };
    onSnapshotReady?: (ready: boolean) => void;
  }) => (
    <div data-testid="stage-stub">
      {mesh.parts.length} parts
      {/* The real stage calls it once its (asynchronously mounted) scene registered the snapshot. */}
      <button type="button" onClick={() => onSnapshotReady?.(true)}>
        stub-scene-mounted
      </button>
    </div>
  ),
}));

// Phase 7b D12: the picture encoder (canvas work) is mocked here; its own
// test covers it.
const encoder = vi.hoisted(() => ({ encodeImage: vi.fn() }));
vi.mock("@/lib/workshop/encode-image", async (original) => ({
  ...(await original<typeof import("@/lib/workshop/encode-image")>()),
  encodeImage: encoder.encodeImage,
}));

const workspace = { id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", name: "Kişisel", type: "personal", role: "owner" };
const ctx = vi.hoisted(() => ({ active: null as unknown }));
vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({ activeWorkspace: ctx.active, user: { id: "u1" }, loading: false }),
}));

const BUILD = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const CALL = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
const CALL2 = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";

const caps = {
  build_usd: "1.50",
  daily_usd: "3.00",
  calls_per_day: 60,
  max_parts: 120,
  max_triangles: 150000,
  max_prompt_chars: 2000,
  max_versions_per_build: 200,
  unsaved_retention_days: 14,
  trash_retention_days: 30,
};

function status(overrides: Partial<WorkshopStatus> = {}): WorkshopStatus {
  return { enabled: true, workspace: workspace.id, caps, today_spent_usd: "0", calls_today: 0, in_flight_call: null, ...overrides };
}

function versionSummary(number: number, origin: WorkshopVersion["origin"] = "build"): WorkshopVersion {
  return {
    id: `0000000${number}-0000-4000-8000-000000000000`,
    number,
    origin,
    parent_number: number > 1 ? 1 : null,
    created_at: "2026-12-12T10:00:00Z",
    part_count: 2,
    triangle_count: 8,
    spec_sha256: "x",
    instruction: number === 1 ? "iki dişli" : "dişliyi büyüt",
  };
}

function build(overrides: Partial<WorkshopBuild> = {}): WorkshopBuild {
  return {
    id: BUILD,
    title: "Saat mekanizması",
    on_shelf: true,
    provider_class: "any",
    unfinished: false,
    current_version: versionSummary(2, "change"),
    version_count: 2,
    call_in_flight: false,
    created_at: "2026-12-12T10:00:00Z",
    updated_at: "2026-12-12T10:05:00Z",
    deleted_at: null,
    purge_at: null,
    ...overrides,
  };
}

const SPEC: WorkshopSpec = {
  schema: "friday.workshop/v1",
  title: "Saat mekanizması",
  units: "mm",
  parts: [
    {
      id: "base_plate",
      kind: "box",
      params: { x: 1, y: 1, z: 1 },
      parent: null,
      transform: { position: [0, 0, 0], rotation: [0, 0, 0], scale: [1, 1, 1] },
      material: "brass",
      label: { text: "Taban plakası", anchor: "top" },
      animation: null,
    },
    {
      id: "hour_gear",
      kind: "gear",
      params: { teeth: 48, module: 1, thickness: 3 },
      parent: "base_plate",
      transform: { position: [0, 0, 6], rotation: [0, 0, 0], scale: [1, 1, 1] },
      material: "steel",
      label: null,
      animation: { kind: "rotate", axis: "z", rpm: 1 },
    },
  ],
};

const RECEIPT: WorkshopReceipt = {
  build: BUILD,
  calls: [
    {
      call: CALL,
      kind: "build",
      status: "succeeded",
      error_code: "",
      prompt_version: "friday_workshop_build v1",
      attempts: 2,
      input_tokens: 5000,
      output_tokens: 1200,
      latency_ms: 4200,
      estimated_cost: "0.033000",
      lines: [
        { provider: "primary", attempts: 1, input_tokens: 0, output_tokens: 0, latency_ms: 100, estimated_cost: "0", error_types: ["timeout"] },
        { provider: "fallback", attempts: 1, input_tokens: 5000, output_tokens: 1200, latency_ms: 4200, estimated_cost: "0.033000", error_types: [] },
      ],
    },
    {
      call: CALL2,
      kind: "change",
      status: "invalid_output",
      error_code: "workshop_invalid_output",
      prompt_version: "friday_workshop_change v1",
      attempts: 1,
      input_tokens: 3000,
      output_tokens: 400,
      latency_ms: 1000,
      estimated_cost: "0.015000",
      lines: [{ provider: "fallback", attempts: 1, input_tokens: 3000, output_tokens: 400, latency_ms: 1000, estimated_cost: "0.015000", error_types: [] }],
    },
  ],
  total_usd: "0.048000",
  today_workspace_usd: "0.120000",
  calls_today: 4,
  caps: { ...caps, effective_daily_usd: "3.00" },
};

function callRow(overrides: Partial<WorkshopCall> = {}): WorkshopCall {
  return {
    id: CALL,
    build: BUILD,
    kind: "build",
    status: "pending",
    error_code: "",
    error_reason: "",
    error_path: "",
    classified_as: "",
    base_version: null,
    result_version: null,
    routed_by: null,
    follow_up: null,
    created_at: "2026-12-12T10:00:00Z",
    started_at: null,
    finished_at: null,
    ...overrides,
  };
}

type Route = (url: string, init?: RequestInit) => unknown | Response;
let routes: Record<string, Route>;
let fetchMock: ReturnType<typeof vi.fn>;

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

function install() {
  fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const path = input.split("?")[0]!;
    const route = routes[`${method} ${path}`];
    if (!route) throw new Error(`unexpected ${method} ${input}`);
    const result = route(input, init);
    return result instanceof Response ? result : json(result);
  });
  vi.stubGlobal("fetch", fetchMock);
}

function baseRoutes(): Record<string, Route> {
  return {
    "GET /api/workshop/status": () => status(),
    "GET /api/workshop/drafts": () => ({ drafts: [] }),
    "GET /api/workshop/builds": () => ({ builds: [build()], page: 1, has_next: false }),
    [`GET /api/workshop/builds/${BUILD}`]: () => build(),
    [`GET /api/workshop/builds/${BUILD}/versions`]: () => ({
      build: BUILD,
      current_number: 2,
      versions: [versionSummary(1), versionSummary(2, "change")],
    }),
    [`GET /api/workshop/builds/${BUILD}/receipt`]: () => RECEIPT,
    [`GET /api/workshop/builds/${BUILD}/versions/2`]: () => ({ ...versionSummary(2, "change"), spec: SPEC }),
    [`GET /api/workshop/builds/${BUILD}/versions/2/mesh`]: () => meshBody([tetra("base_plate"), tetra("hour_gear")]),
  };
}

const posts = (suffix: string) =>
  fetchMock.mock.calls.filter(([url, init]) => (init as RequestInit | undefined)?.method === "POST" && String(url).split("?")[0]!.endsWith(suffix));

beforeEach(() => {
  ctx.active = workspace;
  routes = baseRoutes();
  install();
});

afterEach(() => vi.unstubAllGlobals());

async function openFromShelf() {
  const user = userEvent.setup();
  renderWithClient(<WorkshopView />);
  const row = await screen.findByTestId(`workshop-build-${BUILD}`);
  await user.click(within(row).getByRole("button", { name: tr.workshop.build.open }));
  await screen.findByTestId("stage-stub");
  return user;
}

describe("WorkshopView", () => {
  it("says the pack is off when the status probe answers 404", async () => {
    routes["GET /api/workshop/status"] = () => json({ detail: "Not found." }, 404);
    renderWithClient(<WorkshopView />);
    expect(await screen.findByText(tr.workshop.disabled)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: tr.workshop.prompt.send })).not.toBeInTheDocument();
  });

  it("is personal-only", () => {
    ctx.active = { ...workspace, type: "company" };
    renderWithClient(<WorkshopView />);
    expect(screen.getByText(tr.workshop.personalOnly)).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("opens a shelf build with reads only: no POST calls", async () => {
    await openFromShelf();
    expect(screen.getByTestId("workshop-build-title")).toHaveTextContent("Saat mekanizması");
    expect(screen.getByText("Taban plakası")).toBeInTheDocument();
    expect(within(screen.getByTestId("workshop-part-list")).getByText(tr.workshop.parts.noLabel)).toBeInTheDocument();
    expect(posts("/api/workshop/calls")).toHaveLength(0);
    expect(fetchMock.mock.calls.every(([, init]) => ((init as RequestInit | undefined)?.method ?? "GET") === "GET")).toBe(true);
  });

  it("enables the studio finish only once the stage's scene registered its snapshot", async () => {
    routes["GET /api/workshop/status"] = () =>
      status({
        finish: {
          local: true,
          any: false,
          styles: ["studio", "miniature"],
          sizes: ["1024x1024"],
          default_size: "1024x1024",
          note_max_chars: 300,
          background: "#8a8f98",
        },
      } as Partial<WorkshopStatus>);
    routes[`GET /api/workshop/builds/${BUILD}/finishes`] = () => ({ build: BUILD, finishes: [], options: {} });
    const user = await openFromShelf();
    const request = await screen.findByRole("button", { name: tr.workshop.finish.request });
    // The stage is shown, but its scene has not mounted yet: no request.
    expect(request).toBeDisabled();
    expect(screen.getByText(tr.workshop.finish.noStage)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "stub-scene-mounted" }));
    await waitFor(() => expect(request).toBeEnabled());
    expect(posts("/finish")).toHaveLength(0);
  });

  it("links the downloads straight to the BFF export routes", async () => {
    await openFromShelf();
    const stl = screen.getByRole("link", { name: tr.workshop.downloads.stlLabel(2) });
    const json = screen.getByRole("link", { name: tr.workshop.downloads.jsonLabel(2) });
    expect(stl).toHaveAttribute("href", `/api/workshop/builds/${BUILD}/versions/2/export.stl`);
    expect(stl).toHaveAttribute("download");
    expect(json).toHaveAttribute("href", `/api/workshop/builds/${BUILD}/versions/2/export.json`);
  });

  it("reverts through the revert endpoint, never POST calls", async () => {
    routes[`POST /api/workshop/builds/${BUILD}/versions/1/revert`] = () =>
      json({ build: build({ current_version: versionSummary(3, "revert") }), version: versionSummary(3, "revert") }, 201);
    const user = await openFromShelf();
    await user.click(screen.getByRole("button", { name: tr.workshop.versions.revertLabel(1) }));
    await waitFor(() => expect(posts("/versions/1/revert")).toHaveLength(1));
    expect(posts("/api/workshop/calls")).toHaveLength(0);
    await waitFor(() => expect(screen.getByTestId("workshop-live")).toHaveTextContent(tr.workshop.versions.reverted(3)));
  });

  it("renders the receipt: per call, per provider, totals and caps", async () => {
    await openFromShelf();
    const receipt = await screen.findByTestId("workshop-receipt");
    expect(within(receipt).getByTestId("workshop-receipt-total")).toHaveTextContent("$0.048");
    expect(within(receipt).getByText("$1.50")).toBeInTheDocument();
    expect(within(receipt).getByText("$0.12")).toBeInTheDocument();
    expect(within(receipt).getByText(tr.workshop.receipt.callsToday(4, 60))).toBeInTheDocument();
    expect(within(receipt).getByText(ERROR_MESSAGES.workshop_invalid_output.message)).toBeInTheDocument();
    expect(within(receipt).getByText(/primary · 1 deneme · timeout/)).toBeInTheDocument();
  });

  it("sends a request, polls the call and opens the new version", async () => {
    routes["GET /api/workshop/builds"] = () => ({ builds: [], page: 1, has_next: false });
    routes["POST /api/workshop/calls"] = () => json({ call: callRow() }, 202);
    routes[`GET /api/workshop/calls/${CALL}`] = () => callRow({ status: "succeeded", result_version: 2 });
    const user = userEvent.setup();
    renderWithClient(<WorkshopView />);
    await user.type(await screen.findByLabelText(tr.workshop.prompt.label), "iki dişlili saat");
    await user.click(screen.getByRole("switch", { name: tr.workshop.prompt.localOnly }));
    await user.click(screen.getByRole("button", { name: tr.workshop.prompt.send }));
    await screen.findByTestId("stage-stub");
    const [url, init] = posts("/api/workshop/calls")[0]!;
    expect(String(url)).toBe(`/api/workshop/calls?workspace=${workspace.id}`);
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({
      text: "iki dişlili saat",
      mode: "auto",
      provider_class: "local",
    });
    expect(posts("/api/workshop/calls")).toHaveLength(1);
    await waitFor(() => expect(screen.getByTestId("workshop-live")).toHaveTextContent(tr.workshop.call.done(2)));
  });

  it("follows a classify call's follow-up", async () => {
    routes["POST /api/workshop/calls"] = () => json({ call: callRow({ kind: "classify" }) }, 202);
    routes[`GET /api/workshop/calls/${CALL}`] = () =>
      callRow({ kind: "classify", status: "succeeded", classified_as: "change", follow_up: CALL2 });
    routes[`GET /api/workshop/calls/${CALL2}`] = () =>
      callRow({ id: CALL2, kind: "change", status: "succeeded", result_version: 2, routed_by: CALL });
    const user = await openFromShelf();
    await user.type(screen.getByLabelText(tr.workshop.prompt.label), "dişliyi büyüt");
    await user.click(screen.getByRole("button", { name: tr.workshop.prompt.send }));
    await waitFor(() => expect(screen.getByTestId("workshop-live")).toHaveTextContent(tr.workshop.call.done(2)));
    expect(fetchMock.mock.calls.some(([url]) => String(url) === `/api/workshop/calls/${CALL2}`)).toBe(true);
    const [, init] = posts("/api/workshop/calls")[0]!;
    expect(JSON.parse(String((init as RequestInit).body))).toMatchObject({ mode: "auto", build: BUILD });
  });

  it("stops polling on a permanent 4xx, forgets the call and says so", async () => {
    routes["POST /api/workshop/calls"] = () => json({ call: callRow({ kind: "change" }) }, 202);
    routes[`GET /api/workshop/calls/${CALL}`] = () => json({ detail: "Not found.", code: "not_found" }, 404);
    const user = await openFromShelf();
    await user.type(screen.getByLabelText(tr.workshop.prompt.label), "dişliyi büyüt");
    await user.click(screen.getByRole("button", { name: tr.workshop.prompt.send }));
    const alert = await screen.findByText(tr.workshop.call.pollStopped);
    expect(alert.closest("[role=alert]")).not.toBeNull();
    expect(screen.queryByTestId("workshop-call-progress")).not.toBeInTheDocument();
    const polls = () => fetchMock.mock.calls.filter(([url]) => String(url) === `/api/workshop/calls/${CALL}`).length;
    const seen = polls();
    expect(seen).toBe(1);
    await new Promise((resolve) => setTimeout(resolve, 1800));
    expect(polls()).toBe(seen);
    // The send button is usable again: the call is no longer in flight.
    expect(screen.getByLabelText(tr.workshop.prompt.label)).not.toBeDisabled();
  });

  it("shows a failed call's code and reason in Turkish", async () => {
    routes["POST /api/workshop/calls"] = () => json({ call: callRow({ kind: "change" }) }, 202);
    routes[`GET /api/workshop/calls/${CALL}`] = () =>
      callRow({ kind: "change", status: "invalid_output", error_code: "workshop_invalid_output", error_reason: "range", error_path: "$.parts[0]" });
    const user = await openFromShelf();
    await user.click(screen.getByRole("radio", { name: tr.workshop.prompt.modes.change }));
    await user.type(screen.getByLabelText(tr.workshop.prompt.label), "dişliyi büyüt");
    await user.click(screen.getByRole("button", { name: tr.workshop.prompt.send }));
    const expected = `${ERROR_MESSAGES.workshop_invalid_output.message} ${tr.workshop.call.reason(tr.workshop.reasons.range!)}`;
    const alert = await screen.findByText(expected);
    expect(alert.closest("[role=alert]")).not.toBeNull();
    expect(alert.textContent).not.toContain("$.parts");
  });

  it("shows a refused POST calls (cap) and starts nothing", async () => {
    routes["POST /api/workshop/calls"] = () => json({ detail: "cap", code: "workshop_daily_cap" }, 429);
    const user = await openFromShelf();
    await user.type(screen.getByLabelText(tr.workshop.prompt.label), "bir şey");
    await user.click(screen.getByRole("button", { name: tr.workshop.prompt.send }));
    expect(await screen.findByText(ERROR_MESSAGES.workshop_daily_cap.message)).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url]) => String(url).startsWith("/api/workshop/calls/"))).toBe(false);
  });

  it("disables send while a call is in flight and resumes polling it", async () => {
    routes["GET /api/workshop/status"] = () =>
      status({ in_flight_call: { id: CALL, build: BUILD, kind: "build", status: "running" } });
    routes[`GET /api/workshop/calls/${CALL}`] = () => callRow({ status: "running" });
    const user = userEvent.setup();
    renderWithClient(<WorkshopView />);
    await user.type(await screen.findByLabelText(tr.workshop.prompt.label), "x");
    expect(screen.getByRole("button", { name: tr.workshop.prompt.send })).toBeDisabled();
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url) === `/api/workshop/calls/${CALL}`)).toBe(true),
    );
  });
});

describe("callOutcomeMessage", () => {
  it.each(Object.keys(ERROR_MESSAGES).filter((code) => code.startsWith("workshop_")))("%s has a Turkish message", (code) => {
    expect(callOutcomeMessage(callRow({ status: "failed", error_code: code }))).toBe(
      ERROR_MESSAGES[code as keyof typeof ERROR_MESSAGES].message,
    );
  });

  it("labels every D3 reason", () => {
    for (const reason of ["parse", "too_large", "schema", "range", "id", "parent", "cycle", "depth", "label", "profile", "triangles", "patch"]) {
      expect(tr.workshop.reasons[reason], reason).toBeTruthy();
    }
  });
});

// Phase 7b D4/D12: voice drafts -- `?draft=` fills the prompt box and
// nothing is sent until the owner presses "Gönder".
describe("WorkshopView voice drafts", () => {
  const DRAFT = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
  const DRAFT2 = "ffffffff-ffff-4fff-8fff-ffffffffffff";

  function draftRow(text: string, id = DRAFT) {
    return { id, text, source: "voice", created_at: "2026-12-12T10:00:00Z", expires_at: "2026-12-13T10:00:00Z", opened_at: null };
  }

  const anyPost = () => fetchMock.mock.calls.filter(([, init]) => ((init as RequestInit | undefined)?.method ?? "GET") !== "GET");

  it("fills the box from ?draft=, focuses it, says it is a voice draft and sends nothing", async () => {
    routes["GET /api/workshop/builds"] = () => ({ builds: [], page: 1, has_next: false });
    routes[`GET /api/workshop/drafts/${DRAFT}`] = () => draftRow("bana bir saat mekanizması tasarla");
    renderWithClient(<WorkshopView draftId={DRAFT} />);
    const box = await screen.findByLabelText(tr.workshop.prompt.label);
    await waitFor(() => expect(box).toHaveValue("bana bir saat mekanizması tasarla"));
    expect(box).toHaveFocus();
    expect(screen.getByTestId("workshop-draft-notice")).toHaveTextContent(tr.workshop.drafts.prefilled);
    expect(screen.getByRole("radio", { name: tr.workshop.prompt.modes.new })).toBeChecked();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(posts("/api/workshop/calls")).toHaveLength(0);
    expect(anyPost()).toHaveLength(0);
  });

  it("keeps a hostile draft text as the textarea's literal value", async () => {
    const hostile = "<img src=x onerror=alert(1)> {{7*7}} ${7*7}";
    routes[`GET /api/workshop/drafts/${DRAFT}`] = () => draftRow(hostile);
    renderWithClient(<WorkshopView draftId={DRAFT} />);
    const box = await screen.findByLabelText(tr.workshop.prompt.label);
    await waitFor(() => expect(box).toHaveValue(hostile));
    expect(document.querySelector("img")).toBeNull();
    expect(screen.queryByText("49")).not.toBeInTheDocument();
    expect(anyPost()).toHaveLength(0);
  });

  it("says the draft was not found and leaves the box empty", async () => {
    routes[`GET /api/workshop/drafts/${DRAFT}`] = () => json({ detail: "Not found." }, 404);
    renderWithClient(<WorkshopView draftId={DRAFT} />);
    expect(await screen.findByTestId("workshop-draft-missing")).toHaveTextContent(tr.workshop.drafts.notFound);
    expect(screen.getByLabelText(tr.workshop.prompt.label)).toHaveValue("");
    expect(anyPost()).toHaveLength(0);
  });

  it("ignores a malformed draft id", async () => {
    renderWithClient(<WorkshopView draftId="../calls" />);
    await screen.findByLabelText(tr.workshop.prompt.label);
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/drafts/"))).toBe(false);
  });

  it("sends only on the owner's click, naming the draft, with the text in the box", async () => {
    routes["GET /api/workshop/builds"] = () => ({ builds: [], page: 1, has_next: false });
    routes[`GET /api/workshop/drafts/${DRAFT}`] = () => draftRow("bana bir saat tasarla");
    routes["POST /api/workshop/calls"] = () => json({ call: callRow() }, 202);
    routes[`GET /api/workshop/calls/${CALL}`] = () => callRow({ status: "succeeded", result_version: 2 });
    const user = userEvent.setup();
    renderWithClient(<WorkshopView draftId={DRAFT} />);
    const box = await screen.findByLabelText(tr.workshop.prompt.label);
    await waitFor(() => expect(box).toHaveValue("bana bir saat tasarla"));
    await user.type(box, " iki dişli");
    expect(posts("/api/workshop/calls")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: tr.workshop.prompt.send }));
    await waitFor(() => expect(posts("/api/workshop/calls")).toHaveLength(1));
    const [, init] = posts("/api/workshop/calls")[0]!;
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({
      text: "bana bir saat tasarla iki dişli",
      mode: "new",
      provider_class: "any",
      draft: DRAFT,
    });
  });

  it("drops a draft that stopped being live, keeps the text and resends without it", async () => {
    routes["GET /api/workshop/builds"] = () => ({ builds: [], page: 1, has_next: false });
    routes[`GET /api/workshop/drafts/${DRAFT}`] = () => draftRow("bana bir saat tasarla");
    let calls = 0;
    routes["POST /api/workshop/calls"] = () => {
      calls += 1;
      return calls === 1
        ? json({ detail: "The voice draft is not live.", code: "invalid", reason: "draft" }, 400)
        : json({ call: callRow() }, 202);
    };
    routes[`GET /api/workshop/calls/${CALL}`] = () => callRow({ status: "succeeded", result_version: 2 });
    const user = userEvent.setup();
    renderWithClient(<WorkshopView draftId={DRAFT} />);
    const box = await screen.findByLabelText(tr.workshop.prompt.label);
    await waitFor(() => expect(box).toHaveValue("bana bir saat tasarla"));
    await user.click(screen.getByRole("button", { name: tr.workshop.prompt.send }));
    expect(await screen.findByTestId("workshop-draft-gone")).toHaveTextContent(tr.workshop.drafts.gone);
    expect(box).toHaveValue("bana bir saat tasarla");
    await user.click(screen.getByRole("button", { name: tr.workshop.prompt.send }));
    await waitFor(() => expect(posts("/api/workshop/calls")).toHaveLength(2));
    const bodies = posts("/api/workshop/calls").map(([, init]) => JSON.parse(String((init as RequestInit).body)));
    expect(bodies[0]).toMatchObject({ draft: DRAFT });
    expect(bodies[1]).not.toHaveProperty("draft");
    expect(bodies[1]).toMatchObject({ text: "bana bir saat tasarla", mode: "new" });
  });

  it("lists live drafts; opening one fills the box, dismissing one posts dismiss only", async () => {
    routes["GET /api/workshop/drafts"] = () => ({
      drafts: [draftRow("atölyede bir kutu yap"), draftRow("bir vinç tasarla", DRAFT2)],
    });
    routes[`GET /api/workshop/drafts/${DRAFT}`] = () => draftRow("atölyede bir kutu yap");
    routes[`POST /api/workshop/drafts/${DRAFT2}/dismiss`] = () => ({ id: DRAFT2, dismissed: true });
    const user = userEvent.setup();
    renderWithClient(<WorkshopView />);
    const strip = await screen.findByTestId("workshop-drafts");
    const first = within(strip).getByTestId(`workshop-draft-${DRAFT}`);
    await user.click(within(first).getByRole("button", { name: tr.workshop.drafts.open }));
    await waitFor(() => expect(screen.getByLabelText(tr.workshop.prompt.label)).toHaveValue("atölyede bir kutu yap"));
    const second = within(strip).getByTestId(`workshop-draft-${DRAFT2}`);
    await user.click(within(second).getByRole("button", { name: tr.workshop.drafts.dismiss }));
    await waitFor(() => expect(posts(`/api/workshop/drafts/${DRAFT2}/dismiss`)).toHaveLength(1));
    expect(posts("/api/workshop/calls")).toHaveLength(0);
  });

  it("starts a new build from a picture: mode locked to new, reference sent, receipt marked", async () => {
    const REF = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";
    encoder.encodeImage.mockResolvedValue({
      blob: new File(["jpeg"], "out.jpg", { type: "image/jpeg" }),
      type: "image/jpeg",
      width: 800,
      height: 600,
    });
    routes["GET /api/workshop/status"] = () => status({ vision: { local: true, any: false } });
    routes["GET /api/workshop/builds"] = () => ({ builds: [], page: 1, has_next: false });
    routes["POST /api/workshop/references"] = () =>
      json(
        {
          reference: {
            id: REF,
            content_type: "image/jpeg",
            width: 800,
            height: 600,
            size: 100,
            sha256: "0".repeat(64),
            source: "upload",
            provider_class: "local",
            build: null,
            created_at: "2026-12-12T10:00:00Z",
            deleted_at: null,
            image_url: `/api/workshop/references/${REF}/image`,
          },
        },
        201,
      );
    routes["POST /api/workshop/calls"] = () => json({ call: callRow() }, 202);
    routes[`GET /api/workshop/calls/${CALL}`] = () => callRow({ status: "succeeded", result_version: 2 });
    routes[`GET /api/workshop/builds/${BUILD}/receipt`] = () => ({
      ...RECEIPT,
      calls: [{ ...RECEIPT.calls[0]!, from_image: true, image_cloud_allowed: false }],
    });
    const user = userEvent.setup();
    renderWithClient(<WorkshopView />);
    await user.type(await screen.findByLabelText(tr.workshop.prompt.label), "bu planı kur");
    await user.upload(
      screen.getByTestId("workshop-reference-input"),
      new File(["raw"], "plan.jpg", { type: "image/jpeg" }),
    );
    const thumb = await screen.findByTestId("workshop-reference-thumbnail");
    expect(thumb).toHaveAttribute("src", `/api/workshop/references/${REF}/image`);
    expect(posts("/api/workshop/calls")).toHaveLength(0); // the upload starts no call
    expect(screen.getByRole("radio", { name: tr.workshop.prompt.modes.auto })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: tr.workshop.prompt.send }));
    await waitFor(() => expect(posts("/api/workshop/calls")).toHaveLength(1));
    const [, init] = posts("/api/workshop/calls")[0]!;
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({
      text: "bu planı kur",
      mode: "new",
      provider_class: "any",
      reference: REF,
    });
    const receipt = await screen.findByTestId("workshop-receipt");
    expect(within(receipt).getByText(new RegExp(tr.workshop.receipt.fromImage))).toBeInTheDocument();
    expect(within(receipt).queryByText(new RegExp(tr.workshop.receipt.imageCloud))).not.toBeInTheDocument();
  });
});
