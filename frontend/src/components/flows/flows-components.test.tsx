import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { FlowDetailView } from "@/components/flows/FlowDetailView";
import { FlowRunDetailPage } from "@/components/flows/FlowRunDetail";
import { FlowsView } from "@/components/flows/FlowsView";
import { HudFlowsPanel, showFlowsPanel } from "@/components/hud/HudFlowsPanel";
import { EMPTY_FLOWS, applyHudFrame, parseHudFrame } from "@/lib/hud/events";
import { EFFECT_LABELS, TRIGGER_LABELS, codeLabel, describeTrigger } from "@/lib/api/flows";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/contexts/workspace-context", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "w1", name: "Kişisel", type: "personal", role: "owner" } }),
}));

type Handler = (init?: RequestInit) => Response;

function stub(routes: Record<string, Handler | Handler[]>) {
  const calls: { url: string; method: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const raw = init?.body;
      calls.push({ url, method: init?.method ?? "GET", body: typeof raw === "string" ? JSON.parse(raw) : null });
      const key = `${init?.method ?? "GET"} ${url}`;
      const entry = routes[key];
      if (!entry) throw new Error(`unexpected ${key}`);
      const handler: Handler = Array.isArray(entry) ? (entry.length > 1 ? entry.shift()! : entry[0]!) : entry;
      return handler(init);
    }),
  );
  return calls;
}

const json = (body: unknown, status = 200) => () => new Response(JSON.stringify(body), { status });
const empty = (status: number) => () => new Response(null, { status });

function flow(overrides: Record<string, unknown> = {}) {
  return {
    id: "f1",
    workspace: "w1",
    name: "Sabah özeti",
    description: "",
    enabled: true,
    created_at: "2026-12-01T07:00:00Z",
    updated_at: "2026-12-01T07:00:00Z",
    next_run_at: null,
    webhook_configured: false,
    webhook_secret_set_at: null,
    latest_version: { id: "v2", number: 2, status: "draft" },
    approved_version: { id: "v1", number: 1, trigger: { kind: "schedule", at: "09:00", weekdays: [0, 2] } },
    ...overrides,
  };
}

function version(n: number, status: string) {
  return {
    id: `v${n}`,
    number: n,
    status,
    sha256: String(n).repeat(64),
    definition: { schema: 1, trigger: { kind: "manual" }, steps: [] },
    effect_allowlist: null,
    created_at: "2026-12-01T07:00:00Z",
    approved_at: null,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  push.mockReset();
});

describe("describeTrigger", () => {
  it("renders each trigger shape in Turkish", () => {
    expect(describeTrigger({ kind: "manual" })).toBe("Elle");
    expect(describeTrigger({ kind: "webhook" })).toBe("Webhook");
    expect(describeTrigger({ kind: "schedule", every_minutes: 15 })).toBe("Her 15 dakikada");
    expect(describeTrigger({ kind: "schedule", at: "09:00" })).toBe("Her gün 09:00");
    expect(describeTrigger({ kind: "schedule", at: "09:00", weekdays: [0, 2] })).toBe("Pzt, Çar 09:00");
    expect(describeTrigger({ kind: "event", event: "nodes.came_online" })).toBe(
      "Olay: Cihaz çevrimiçi oldu",
    );
    expect(
      describeTrigger({ kind: "event", event: "flows.run_finished", condition: "status=failed" }),
    ).toBe("Olay: Akış çalışması bitti (status=failed)");
    expect(describeTrigger({ kind: "error" })).toBe("Hata akışı (başka bir akış başarısız olunca)");
    expect(describeTrigger({ kind: "poll", tool: "hn_search", every_minutes: 30 })).toBe(
      "Yoklama: hn_search, her 30 dakikada",
    );
    expect(describeTrigger({ kind: "subflow" })).toBe("Alt akış (başka bir akış çağırınca)");
    expect(describeTrigger({ kind: "subflow", inputs: ["who", "lang"], output: "t" })).toBe(
      "Alt akış (başka bir akış çağırınca; girdiler: who, lang)",
    );
  });

  it("names every subflow code and effect in Turkish", () => {
    for (const code of [
      "subflow_failed",
      "subflow_cancelled",
      "subflow_unavailable",
      "subflow_throttled",
      "subflow_cycle",
      "subflow_too_deep",
      "subflow_drift",
      "subflow_invalid",
      "subflow_in_loop",
      "subflow_not_callable",
      "subflow_input_mismatch",
      "subflow_output_invalid",
      "subflow_missing",
      "too_many_subflows",
    ]) {
      expect(codeLabel(code)).not.toBe(code);
    }
    expect(EFFECT_LABELS.subflow).toBe("Alt akış çağırır");
    expect(TRIGGER_LABELS.subflow).toBe("Alt akış");
  });
});

describe("FlowsView", () => {
  it("lists flows and creates a draft, then opens it", async () => {
    const calls = stub({
      "GET /api/flows?workspace=w1": json({ flows: [flow()] }),
      "POST /api/flows?workspace=w1": json(flow({ id: "f9" }), 201),
    });
    render(<FlowsView />);
    const row = await screen.findByTestId("flow-f1");
    expect(within(row).getByText("Sabah özeti")).toBeInTheDocument();
    expect(within(row).getByText("Pzt, Çar 09:00")).toBeInTheDocument();
    expect(within(row).getByText("v2 · Taslak")).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("Ad"), "Yeni");
    await userEvent.click(screen.getByRole("button", { name: "Taslak olarak kaydet" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/flows/f9"));
    const post = calls.find((c) => c.method === "POST")!;
    expect(post.body).toMatchObject({ name: "Yeni", definition: { schema: 1 } });
  });

  it("shows a JSON error without a request and the server's problems", async () => {
    const calls = stub({
      "GET /api/flows?workspace=w1": json({ flows: [] }),
      "POST /api/flows?workspace=w1": json(
        { code: "invalid_definition", detail: "x", problems: [{ path: "steps[0].tool", code: "unknown_tool" }] },
        400,
      ),
    });
    render(<FlowsView />);
    await screen.findByTestId("flows-empty");
    await userEvent.type(screen.getByLabelText("Ad"), "Bozuk");
    const editor = screen.getByLabelText("Tanım");
    await userEvent.clear(editor);
    await userEvent.type(editor, "nope");
    await userEvent.click(screen.getByRole("button", { name: "Taslak olarak kaydet" }));
    expect(await screen.findByText("Tanım geçerli bir JSON değil.")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);

    await userEvent.clear(editor);
    await userEvent.type(editor, "{{}");
    await userEvent.click(screen.getByRole("button", { name: "Taslak olarak kaydet" }));
    const problems = await screen.findByTestId("flow-problems");
    expect(within(problems).getByText("steps[0].tool")).toBeInTheDocument();
    expect(within(problems).getByText(/Bilinmeyen araç/)).toBeInTheDocument();
  });
});

describe("FlowsView drafts", () => {
  it("fills the editor with Friday's draft and saves nothing by itself", async () => {
    const calls = stub({
      "GET /api/flows?workspace=w1": json({ flows: [] }),
      "POST /api/flows/draft?workspace=w1": json({
        name: "Sabah selamı",
        definition: { schema: 1, trigger: { kind: "manual" }, steps: [{ id: "r", kind: "read", tool: "x" }] },
        problems: [{ path: "steps[0].tool", code: "unknown_tool" }],
      }),
    });
    render(<FlowsView />);
    await screen.findByTestId("flows-empty");
    await userEvent.type(screen.getByLabelText("Akış tarifi"), "Her sabah selam ver");
    await userEvent.click(screen.getByRole("button", { name: "Taslak yaz" }));
    await screen.findByTestId("flow-draft-notice");
    expect(screen.getByLabelText("Ad")).toHaveValue("Sabah selamı");
    expect((screen.getByLabelText("Tanım") as HTMLTextAreaElement).value).toContain('"tool": "x"');
    expect(within(screen.getByTestId("flow-problems")).getByText(/Bilinmeyen araç/)).toBeInTheDocument();
    expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual([
      "GET /api/flows?workspace=w1",
      "POST /api/flows/draft?workspace=w1",
    ]);
    expect(calls[1]!.body).toEqual({ request: "Her sabah selam ver" });
  });

  it("shows the flow code for an unusable draft", async () => {
    stub({
      "GET /api/flows?workspace=w1": json({ flows: [] }),
      "POST /api/flows/draft?workspace=w1": json({ code: "draft_unusable", detail: "x" }, 400),
    });
    render(<FlowsView />);
    await screen.findByTestId("flows-empty");
    await userEvent.type(screen.getByLabelText("Akış tarifi"), "?");
    await userEvent.click(screen.getByRole("button", { name: "Taslak yaz" }));
    expect(await screen.findByText(/kullanılabilir bir taslak üretemedi/)).toBeInTheDocument();
  });
});

describe("FlowDetailView", () => {
  function routes(extra: Record<string, Handler | Handler[]> = {}) {
    return {
      "GET /api/flows/f1": json(flow()),
      "GET /api/flows/f1/versions": json({ versions: [version(2, "draft"), version(1, "approved")] }),
      "GET /api/flows/f1/runs": json({ runs: [] }),
      "GET /api/flows/subflow-targets?workspace=w1": json({ targets: [] }),
      ...extra,
    };
  }

  it("approves a draft with the hashes its review showed", async () => {
    const calls = stub(
      routes({
        "GET /api/flows/f1/versions/v2/review": json({
          ...version(2, "draft"),
          review: {
            sha256: "2".repeat(64),
            allowlist: [{ effect: "read_tool", subject: "calendar_today", fingerprint: "abc" }],
            allowlist_hash: "h".repeat(64),
            problems: [],
            approvable: true,
          },
        }),
        "POST /api/flows/f1/versions/v2/approve": json(version(2, "approved")),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const draft = await screen.findByTestId("flow-version-2");
    await userEvent.click(within(draft).getByRole("button", { name: "İncele ve onayla" }));
    const review = await screen.findByTestId("flow-review");
    expect(within(review).getByText("calendar_today")).toBeInTheDocument();
    expect(within(review).getByText("Okuma aracı")).toBeInTheDocument();
    await userEvent.click(within(review).getByRole("button", { name: "Onayla" }));
    await screen.findByText(/v2 onaylandı/);
    const approve = calls.find((c) => c.url.endsWith("/approve"))!;
    expect(approve.body).toEqual({ sha256: "2".repeat(64), allowlist_hash: "h".repeat(64) });
  });

  it("a conflict drops the stale review so the owner reviews again", async () => {
    stub(
      routes({
        "GET /api/flows/f1/versions/v2/review": json({
          ...version(2, "draft"),
          review: { sha256: "2".repeat(64), allowlist: [], allowlist_hash: "h".repeat(64), problems: [], approvable: true },
        }),
        "POST /api/flows/f1/versions/v2/approve": json({ code: "conflict", detail: "x" }, 409),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const draft = await screen.findByTestId("flow-version-2");
    await userEvent.click(within(draft).getByRole("button", { name: "İncele ve onayla" }));
    await userEvent.click(within(await screen.findByTestId("flow-review")).getByRole("button", { name: "Onayla" }));
    await waitFor(() => expect(screen.queryByTestId("flow-review")).not.toBeInTheDocument());
    expect(within(draft).getByRole("button", { name: "İncele ve onayla" })).toBeInTheDocument();
  });

  it("a review with problems cannot be approved", async () => {
    stub(
      routes({
        "GET /api/flows/f1/versions/v2/review": json({
          ...version(2, "draft"),
          review: {
            sha256: "2".repeat(64),
            allowlist: [],
            allowlist_hash: "h".repeat(64),
            problems: [{ path: "steps[0].args.repo", code: "unpinned_scope" }],
            approvable: false,
          },
        }),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const draft = await screen.findByTestId("flow-version-2");
    await userEvent.click(within(draft).getByRole("button", { name: "İncele ve onayla" }));
    const review = await screen.findByTestId("flow-review");
    expect(within(review).getByText(/Kapsam alanı sabit değil/)).toBeInTheDocument();
    expect(within(review).getByRole("button", { name: "Onayla" })).toBeDisabled();
  });

  it("starts a run with an input object and refuses a non-object", async () => {
    const calls = stub(routes({ "POST /api/flows/f1/runs": empty(202) }));
    render(<FlowDetailView flowId="f1" />);
    const input = await screen.findByLabelText("Girdi (isteğe bağlı JSON nesnesi)");
    await userEvent.type(input, "[[1]");
    await userEvent.click(screen.getByRole("button", { name: "Çalıştır" }));
    expect(await screen.findByText("Girdi bir JSON nesnesi olmalı.")).toBeInTheDocument();
    await userEvent.clear(input);
    await userEvent.type(input, '{{"name": "Ada"}');
    await userEvent.click(screen.getByRole("button", { name: "Çalıştır" }));
    await screen.findByText("Çalışma başlatıldı.");
    expect(calls.find((c) => c.method === "POST")!.body).toEqual({ input: { name: "Ada" } });
  });

  it("shows a new webhook secret once", async () => {
    stub(
      routes({
        "POST /api/flows/f1/webhook-secret": json({ secret: "s3cr3t", url: "/api/v1/flows/hooks/f1" }, 201),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    await screen.findByTestId("flow-detail");
    await userEvent.click(screen.getByText("Webhook"));
    await userEvent.click(screen.getByRole("button", { name: "Sır oluştur" }));
    const shown = await screen.findByTestId("flow-webhook-secret");
    expect(within(shown).getByText("s3cr3t")).toBeInTheDocument();
    await userEvent.click(within(shown).getByRole("button", { name: "Kaydettim, gizle" }));
    expect(screen.queryByText("s3cr3t")).not.toBeInTheDocument();
  });

  it("moves the flow to the trash after confirmation", async () => {
    const calls = stub(routes({ "DELETE /api/flows/f1": empty(204) }));
    render(<FlowDetailView flowId="f1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Sil" }));
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    await userEvent.click(await screen.findByRole("button", { name: "Çöp kutusuna taşı" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/flows"));
    expect(calls.filter((c) => c.method === "DELETE")).toHaveLength(1);
  });

  it("sets an error flow from the workspace's other flows and shows the warning", async () => {
    const handler = flow({ id: "f2", name: "Hata işleyici", approved_version: null });
    stub(
      routes({
        "GET /api/flows?workspace=w1": json({ flows: [flow(), handler] }),
        "PATCH /api/flows/f1": json(flow({ error_flow: "f2", error_flow_warning: "not_error_flow" })),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const select = await screen.findByLabelText("Hata akışı");
    await waitFor(() => expect(select).not.toBeDisabled());
    const options = within(select).getAllByRole("option").map((o) => o.textContent);
    // Never the flow itself; a flow without the error trigger is marked.
    expect(options).toEqual(["Yok", "Hata işleyici (hata tetikleyicisi yok)"]);
    // After the PATCH the page reloads the flow with the server's warning.
    const calls = stub(
      routes({
        "GET /api/flows/f1": json(flow({ error_flow: "f2", error_flow_warning: "not_error_flow" })),
        "GET /api/flows?workspace=w1": json({ flows: [flow(), handler] }),
        "PATCH /api/flows/f1": json(flow({ error_flow: "f2" })),
      }),
    );
    await userEvent.selectOptions(select, "f2");
    await screen.findByText("Hata akışı ayarlandı.");
    expect(await screen.findByTestId("flow-error-flow-warning")).toHaveTextContent(
      /tetikleyicisi hata akışı değil/,
    );
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ error_flow: "f2" });
  });

  it("shows the refusal code when the error flow is invalid", async () => {
    stub(
      routes({
        "GET /api/flows?workspace=w1": json({ flows: [flow(), flow({ id: "f2", name: "B" })] }),
        "PATCH /api/flows/f1": json({ code: "error_flow_invalid", detail: "x" }, 400),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const select = await screen.findByLabelText("Hata akışı");
    await waitFor(() => expect(select).not.toBeDisabled());
    await userEvent.selectOptions(select, "f2");
    expect(await screen.findByText(/başka, silinmemiş bir akış olmalı/)).toBeInTheDocument();
  });

  it("shows a poll trigger's state and resets it", async () => {
    const trigger = { kind: "poll", tool: "feed_items", args: { feed: "blog" }, every_minutes: 15 };
    const polled = flow({
      approved_version: { id: "v1", number: 1, trigger },
      poll_state: {
        baselined_at: "2026-12-01T07:00:00Z",
        last_polled_at: "2026-12-01T07:15:00Z",
        last_outcome: "poll_truncated",
        failures: 2,
      },
    });
    const calls = stub(
      routes({
        "GET /api/flows/f1": [json(polled), json(flow({ approved_version: polled.approved_version, poll_state: null }))],
        "GET /api/flows?workspace=w1": json({ flows: [polled] }),
        "POST /api/flows/f1/poll/reset": json(flow({ poll_state: null })),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const state = await screen.findByTestId("flow-poll-state");
    expect(state).toHaveTextContent(/sınırı düşür/);
    expect(state).toHaveTextContent(/art arda 2 hata/);
    expect(screen.getByTestId("flow-trigger")).toHaveTextContent("Yoklama: feed_items, her 15 dakikada");
    await userEvent.click(screen.getByRole("button", { name: "Sıfırla" }));
    await screen.findByText(/Yoklama sıfırlandı/);
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/flows/f1/poll/reset")).toBe(true);
    expect(await screen.findByTestId("flow-poll-state")).toHaveTextContent(/Henüz başlangıç alınmadı/);
  });

  it("labels a rate-limited poll and the read failure codes in Turkish", async () => {
    expect(codeLabel("poll_rate_limited")).toMatch(/istek sınırına ulaştı/);
    for (const code of ["read_refused", "read_unavailable", "read_failed"]) {
      expect(codeLabel(code)).not.toBe(code);
    }
    const trigger = { kind: "poll", tool: "github_issues", args: { owner: "o", repo: "r" }, every_minutes: 15 };
    const limited = flow({
      approved_version: { id: "v1", number: 1, trigger },
      poll_state: {
        baselined_at: null,
        last_polled_at: "2026-12-01T07:15:00Z",
        last_outcome: "poll_rate_limited",
        failures: 0,
      },
    });
    stub(
      routes({
        "GET /api/flows/f1": json(limited),
        "GET /api/flows?workspace=w1": json({ flows: [limited] }),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const state = await screen.findByTestId("flow-poll-state");
    expect(state).toHaveTextContent(/istek sınırına ulaştı/);
    expect(state).not.toHaveTextContent(/poll_rate_limited/);
  });

  it("shows why a poll flow has not baselined yet", async () => {
    const trigger = { kind: "poll", tool: "feed_items", args: { feed: "blog" }, every_minutes: 15 };
    const failing = flow({
      approved_version: { id: "v1", number: 1, trigger },
      poll_state: null,
      poll_failure: "read_unavailable",
    });
    stub(
      routes({
        "GET /api/flows/f1": json(failing),
        "GET /api/flows?workspace=w1": json({ flows: [failing] }),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const state = await screen.findByTestId("flow-poll-state");
    expect(state).toHaveTextContent(/Henüz başlangıç alınmadı/);
    expect(state).toHaveTextContent(/Son yoklama başarısız: Okuma kaynağına şu anda ulaşılamadı/);
    expect(screen.getByRole("button", { name: "Sıfırla" })).toBeDisabled();
  });

  it("toggles the flow off", async () => {
    const calls = stub(routes({ "PATCH /api/flows/f1": json(flow({ enabled: false })) }));
    render(<FlowDetailView flowId="f1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Kapat" }));
    await screen.findByText(/Akış kapatıldı/);
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ enabled: false });
  });

  it("the subflow picker lists only subflow-targets and inserts a step with every input", async () => {
    const calls = stub(
      routes({
        "GET /api/flows/subflow-targets?workspace=w1": json({
          targets: [
            { id: "f1", name: "Kendisi", version: 1, inputs: [], output: "" },
            { id: "t1", name: "Selamla", version: 3, inputs: ["who", "lang"], output: "t" },
            { id: "t2", name: "Özetle", version: 1, inputs: [], output: "" },
          ],
        }),
        "POST /api/flows/f1/versions": json(version(3, "draft"), 201),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const select = await screen.findByRole("combobox", { name: "Alt akış ekle" });
    await waitFor(() => expect(select).not.toBeDisabled());
    // Only the server's targets, never the flow itself.
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Bir akış seç",
      "Selamla (v3) · girdiler: who, lang",
      "Özetle (v1)",
    ]);
    expect(calls.filter((c) => c.url.startsWith("/api/flows/subflow-targets"))).toHaveLength(1);
    const add = screen.getByRole("button", { name: "Adımı ekle" });
    expect(add).toBeDisabled();
    // Keyboard: the native select follows the save button in tab order and
    // the insert button is reached with Tab and pressed with Enter.
    screen.getByRole("button", { name: "Taslak olarak kaydet" }).focus();
    await userEvent.tab();
    expect(select).toHaveFocus();
    await userEvent.selectOptions(select, "t1");
    await userEvent.tab();
    expect(add).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    await screen.findByText(/"Selamla" çağıran adım taslağa eklendi/);
    const editor = screen.getByLabelText("Tanım") as HTMLTextAreaElement;
    const definition = JSON.parse(editor.value) as { steps: unknown[] };
    expect(definition.steps.at(-1)).toEqual({
      id: "call",
      kind: "subflow",
      flow: "t1",
      input: { who: "", lang: "" },
    });
    // A second call gets a fresh id; the draft is saved only on submit.
    await userEvent.selectOptions(select, "t2");
    await userEvent.click(add);
    const again = JSON.parse((screen.getByLabelText("Tanım") as HTMLTextAreaElement).value) as {
      steps: { id: string }[];
    };
    expect(again.steps.map((s) => s.id)).toEqual(["call", "call_2"]);
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "Taslak olarak kaydet" }));
    await screen.findByText(/Yeni taslak kaydedildi/);
    const post = calls.find((c) => c.method === "POST")!;
    expect((post.body as { definition: { steps: unknown[] } }).definition.steps).toHaveLength(2);
  });

  it("the picker refuses to insert into a definition that is not JSON", async () => {
    stub(
      routes({
        "GET /api/flows/subflow-targets?workspace=w1": json({
          targets: [{ id: "t1", name: "Selamla", version: 1, inputs: [], output: "" }],
        }),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const select = await screen.findByLabelText("Alt akış ekle");
    await waitFor(() => expect(select).not.toBeDisabled());
    const editor = screen.getByLabelText("Tanım");
    await userEvent.clear(editor);
    await userEvent.type(editor, "nope");
    await userEvent.selectOptions(select, "t1");
    await userEvent.click(screen.getByRole("button", { name: "Adımı ekle" }));
    expect(await screen.findByText("Tanım geçerli bir JSON değil.")).toBeInTheDocument();
    expect((editor as HTMLTextAreaElement).value).toBe("nope");
  });

  it.each([
    ["subflow_drift", /onaydan sonra değişti/],
    ["subflow_unavailable", /alt akış kapalı/],
    ["subflow_not_callable", /alt akış tetikleyicili onaylı bir sürümü yok/],
  ])("shows the callers and the %s warning", async (code, text) => {
    stub(
      routes({
        "GET /api/flows/f1": json(
          flow({ called_by: [{ id: "f7", name: "Sabah zinciri" }], subflow_warning: code }),
        ),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const panel = await screen.findByTestId("flow-subflows");
    const callers = within(panel).getByRole("list", { name: "Çağıranlar" });
    expect(within(callers).getByRole("link", { name: "Sabah zinciri" })).toHaveAttribute("href", "/flows/f7");
    expect(within(panel).getByTestId("flow-subflow-warning")).toHaveTextContent(text);
  });

  it("shows nothing about subflows for a flow without callers or a warning", async () => {
    stub(routes({ "GET /api/flows/f1": json(flow({ called_by: [], subflow_warning: "" })) }));
    render(<FlowDetailView flowId="f1" />);
    await screen.findByTestId("flow-detail");
    expect(screen.queryByTestId("flow-subflows")).not.toBeInTheDocument();
  });

  it("reviews a two-level subflow tree and approves with the shown hashes", async () => {
    const calls = stub(
      routes({
        "GET /api/flows/f1/versions/v2/review": json({
          ...version(2, "draft"),
          review: {
            sha256: "2".repeat(64),
            allowlist: [{ effect: "subflow", subject: "c1" }],
            allowlist_hash: "h".repeat(64),
            problems: [],
            approvable: true,
            subflows: [
              {
                flow_id: "c1",
                name: "Orta",
                version: 4,
                allowlist: [
                  { effect: "read_tool", subject: "calendar_today" },
                  { effect: "subflow", subject: "c2" },
                ],
                nested: [
                  {
                    flow_id: "c2",
                    name: "Yaprak",
                    version: 2,
                    allowlist: [{ effect: "approval_request", subject: "fake_send" }],
                    nested: [],
                  },
                ],
              },
            ],
          },
        }),
        "POST /api/flows/f1/versions/v2/approve": json(version(2, "approved")),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const draft = await screen.findByTestId("flow-version-2");
    await userEvent.click(within(draft).getByRole("button", { name: "İncele ve onayla" }));
    const review = await screen.findByTestId("flow-review");
    const middle = within(review).getByTestId("flow-review-subflow-c1");
    expect(within(middle).getByText("Orta")).toBeInTheDocument();
    expect(within(middle).getByText("v4")).toBeInTheDocument();
    const middleList = within(middle).getByRole("list", { name: "Orta izin listesi" });
    expect(within(middleList).getByText("calendar_today")).toBeInTheDocument();
    const leaf = within(middle).getByTestId("flow-review-subflow-c2");
    expect(within(leaf).getByText("Yaprak")).toBeInTheDocument();
    const leafList = within(leaf).getByRole("list", { name: "Yaprak izin listesi" });
    expect(within(leafList).getByText("Onay kartı açar")).toBeInTheDocument();
    expect(within(leafList).getByText("fake_send")).toBeInTheDocument();
    await userEvent.click(within(review).getByRole("button", { name: "Onayla" }));
    await screen.findByText(/v2 onaylandı/);
    const approve = calls.find((c) => c.url.endsWith("/approve"))!;
    expect(approve.body).toEqual({ sha256: "2".repeat(64), allowlist_hash: "h".repeat(64) });
  });

  it("marks a callee that is not callable in the review", async () => {
    stub(
      routes({
        "GET /api/flows/f1/versions/v2/review": json({
          ...version(2, "draft"),
          review: {
            sha256: "2".repeat(64),
            allowlist: [{ effect: "subflow", subject: "c9" }],
            allowlist_hash: "h".repeat(64),
            problems: [{ path: "steps[0].flow", code: "subflow_not_callable" }],
            approvable: false,
            subflows: [{ flow_id: "c9", name: "", version: null, allowlist: [], nested: [] }],
          },
        }),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const draft = await screen.findByTestId("flow-version-2");
    await userEvent.click(within(draft).getByRole("button", { name: "İncele ve onayla" }));
    const review = await screen.findByTestId("flow-review");
    const node = within(review).getByTestId("flow-review-subflow-c9");
    expect(within(node).getByText("Bilinmeyen akış")).toBeInTheDocument();
    expect(within(node).getByText(/alt akış tetikleyicili onaylı bir sürümü yok/)).toBeInTheDocument();
    expect(within(review).getByRole("button", { name: "Onayla" })).toBeDisabled();
  });

  it("badges a child run in the run list", async () => {
    const base = {
      flow: "f1",
      version: 1,
      error_code: "",
      created_at: "2026-12-01T07:00:00Z",
      started_at: null,
      finished_at: null,
      messages: [],
      step_count: 1,
      trigger_depth: 1,
    };
    stub(
      routes({
        "GET /api/flows/f1/runs": json({
          runs: [
            { ...base, id: "r1", trigger_kind: "subflow", status: "succeeded", parent_run: "p1" },
            { ...base, id: "r2", trigger_kind: "manual", status: "succeeded", parent_run: null },
          ],
        }),
      }),
    );
    render(<FlowDetailView flowId="f1" />);
    const list = await screen.findByRole("list", { name: "Çalışmalar" });
    const items = within(list).getAllByRole("listitem");
    expect(within(items[0]!).getByTestId("flow-run-child-badge")).toHaveTextContent("Alt çalıştırma");
    expect(within(items[0]!).getByText(/Alt akış/)).toBeInTheDocument();
    expect(within(items[1]!).queryByTestId("flow-run-child-badge")).not.toBeInTheDocument();
  });
});

describe("FlowRunDetailPage", () => {
  it("shows the error, messages and steps, and cancels a waiting run", async () => {
    const run = {
      id: "r1",
      flow: "f1",
      version: 1,
      trigger_kind: "schedule",
      status: "waiting",
      error_code: "",
      created_at: "2026-12-01T07:00:00Z",
      started_at: null,
      finished_at: null,
      messages: ["Merhaba Ada"],
      step_count: 1,
      input: {},
      steps: [
        {
          step_id: "hello",
          path: "hello",
          kind: "notify",
          position: 0,
          status: "succeeded",
          output: { text: "Merhaba Ada" },
          output_truncated: false,
          error_code: "",
          duration_ms: 4,
        },
      ],
    };
    const calls = stub({
      "GET /api/flows/runs/r1": [
        json(run),
        json({ ...run, status: "cancelled", error_code: "card_rejected" }),
      ],
      "POST /api/flows/runs/r1/cancel": json({ ...run, status: "cancelled" }),
    });
    render(<FlowRunDetailPage runId="r1" />);
    await screen.findByTestId("flow-run-detail");
    expect(screen.getAllByText("Merhaba Ada").length).toBeGreaterThan(0);
    expect(screen.getByText("Onay bekliyor")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Onaylar" })).toHaveAttribute("href", "/approvals");
    await userEvent.click(screen.getByRole("button", { name: "İptal et" }));
    expect(await screen.findByTestId("flow-run-error")).toHaveTextContent("Onay kartı reddedildi");
    expect(calls.some((c) => c.url.endsWith("/cancel"))).toBe(true);
    expect(screen.queryByRole("button", { name: "İptal et" })).not.toBeInTheDocument();
  });
});

describe("FlowRunDetailPage triggers", () => {
  it("shows an error run's trigger, its depth and a retry attempt", async () => {
    const run = {
      id: "r2",
      flow: "f2",
      version: 1,
      trigger_kind: "error",
      trigger_depth: 2,
      status: "succeeded",
      error_code: "",
      created_at: "2026-12-01T07:00:00Z",
      started_at: null,
      finished_at: null,
      messages: [],
      step_count: 2,
      input: {},
      steps: [1, 2].map((attempt) => ({
        step_id: "r",
        path: "r",
        kind: "read",
        position: attempt - 1,
        status: attempt === 1 ? "failed" : "succeeded",
        attempt,
        output: null,
        output_truncated: false,
        error_code: attempt === 1 ? "read_unavailable" : "",
        duration_ms: 3,
      })),
    };
    stub({ "GET /api/flows/runs/r2": json(run) });
    render(<FlowRunDetailPage runId="r2" />);
    await screen.findByTestId("flow-run-detail");
    expect(screen.getByText(/Hata akışı · zincir derinliği 2/)).toBeInTheDocument();
    expect(screen.getAllByTestId("flow-step-attempt").map((e) => e.textContent)).toEqual(["2. deneme"]);
  });
});

describe("FlowRunDetailPage subflows", () => {
  const base = {
    version: 1,
    error_code: "",
    created_at: "2026-12-01T07:00:00Z",
    started_at: null,
    finished_at: null,
    messages: [],
    step_count: 1,
    input: {},
  };

  it("links a child run to its parent run", async () => {
    stub({
      "GET /api/flows/runs/c1": json({
        ...base,
        id: "c1",
        flow: "k1",
        trigger_kind: "subflow",
        trigger_depth: 1,
        status: "succeeded",
        steps: [],
        parent_run: { id: "p1", flow: "f1", flow_name: "Sabah zinciri", step_id: "call" },
        subflow_runs: [],
      }),
    });
    render(<FlowRunDetailPage runId="c1" />);
    await screen.findByTestId("flow-run-detail");
    expect(screen.getByText(/Alt akış · zincir derinliği 1/)).toBeInTheDocument();
    const parent = screen.getByTestId("flow-run-parent");
    expect(parent).toHaveTextContent("Üst çalıştırma: Sabah zinciri · adım call");
    expect(within(parent).getByRole("link", { name: "Sabah zinciri" })).toHaveAttribute(
      "href",
      "/flows/runs/p1",
    );
  });

  it("lists a parent's child runs, says what it waits on and the carried code", async () => {
    stub({
      "GET /api/flows/runs/p1": json({
        ...base,
        id: "p1",
        flow: "f1",
        trigger_kind: "schedule",
        status: "waiting",
        steps: [
          {
            step_id: "call",
            path: "call",
            kind: "subflow",
            position: 0,
            status: "failed",
            output: { run_id: "c0", status: "failed", error_code: "subflow_failed", subflow_error_code: "read_refused" },
            output_truncated: false,
            error_code: "subflow_failed",
            duration_ms: 12,
          },
        ],
        parent_run: null,
        subflow_runs: [
          { id: "c0", flow: "k0", flow_name: "Eski", status: "failed", step_id: "call" },
          { id: "c1", flow: "k1", flow_name: "Selamla", status: "running", step_id: "call_2" },
        ],
      }),
    });
    render(<FlowRunDetailPage runId="p1" />);
    await screen.findByTestId("flow-run-detail");
    expect(screen.queryByTestId("flow-run-parent")).not.toBeInTheDocument();
    const children = screen.getByRole("list", { name: "Alt akış çalışmaları" });
    const links = within(children).getAllByRole("link");
    expect(links.map((link) => link.getAttribute("href"))).toEqual(["/flows/runs/c0", "/flows/runs/c1"]);
    expect(within(links[1]!).getByText("Çalışıyor")).toBeInTheDocument();
    expect(screen.getByText(/alt akışının bitmesini bekliyor/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Onaylar" })).not.toBeInTheDocument();
    expect(screen.getByText("Alt akış başarısız oldu")).toBeInTheDocument();
    expect(screen.getByTestId("flow-step-subflow-error")).toHaveTextContent(
      "Alt akıştaki hata: Okuma aracı reddedildi",
    );
  });
});

describe("HUD flows line", () => {
  it("is hidden with nothing to say and shows counts and the last run", () => {
    expect(showFlowsPanel(EMPTY_FLOWS)).toBe(false);
    expect(showFlowsPanel(undefined)).toBe(false);
    const flows = {
      enabled: 2,
      next_run_at: null,
      running: 1,
      waiting: 1,
      failed_recent: 3,
      last_run: { status: "failed", error_code: "read_refused", finished_at: "2026-12-01T07:00:00Z" },
    };
    expect(showFlowsPanel(flows)).toBe(true);
    render(<HudFlowsPanel flows={flows} />);
    expect(screen.getByText("2 açık")).toBeInTheDocument();
    expect(screen.getByTestId("hud-flows-waiting")).toHaveTextContent("1 çalışma onay bekliyor");
    expect(screen.getByTestId("hud-flows-failed")).toHaveTextContent("Son 24 saatte 3 başarısız");
    expect(screen.getByText(/Başarısız \(Okuma aracı reddedildi\)/)).toBeInTheDocument();
  });

  it("a delta replaces the flows section", () => {
    const section = { approvals: {}, tasks: {}, cost: {}, health: {} };
    const snapshot = parseHudFrame(`data: ${JSON.stringify({ type: "snapshot", workspace: "w1", interval_seconds: 5, ...section })}`);
    const data = applyHudFrame(null, snapshot!);
    expect(data!.flows).toEqual(EMPTY_FLOWS);
    const delta = parseHudFrame(`data: ${JSON.stringify({ type: "delta", flows: { ...EMPTY_FLOWS, enabled: 4 } })}`);
    expect(applyHudFrame(data, delta!)!.flows!.enabled).toBe(4);
  });
});
