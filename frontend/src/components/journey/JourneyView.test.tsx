import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { JourneyView } from "@/components/journey/JourneyView";
import type { JourneyItem } from "@/lib/api/journey";
import { tr } from "@/lib/i18n/tr";
import { cancelDialog, confirmInDialog, findConfirmDialog } from "@/test/confirm";
import { renderWithClient } from "@/test/render";

const copy = tr.journey;
const SKILL = "11111111-1111-4111-8111-111111111111";
const SKILL_VERSION = "21111111-1111-4111-8111-111111111111";
const MEMORY = "22222222-2222-4222-8222-222222222222";
const FACT = "33333333-3333-4333-8333-333333333333";
const INTENT = "44444444-4444-4444-8444-444444444444";
const PERSONAL = "55555555-5555-4555-8555-555555555555";

function item(overrides: Partial<JourneyItem> & Pick<JourneyItem, "kind" | "id">): JourneyItem {
  return {
    title: "x",
    happened_at: "2026-12-05T10:00:00Z",
    event: "approved",
    origin: "owner",
    target_id: overrides.id,
    link: "/memory",
    state: "active",
    personal: false,
    actions: ["edit", "forget"],
    ...overrides,
  };
}

const ITEMS: JourneyItem[] = [
  item({
    kind: "skill",
    id: SKILL_VERSION,
    target_id: SKILL,
    title: "haftalik-rapor",
    origin: "experience",
    proposer: "experience",
    version: 2,
    current: true,
    link: `/skills/${SKILL}`,
  }),
  item({ kind: "memory", id: MEMORY, title: "Kahveyi sade içerim" }),
  item({ kind: "fact", id: FACT, title: "API Hetzner'de çalışıyor", link: "/memory/graph" }),
  item({
    kind: "intent",
    id: INTENT,
    title: "Rapor bitince",
    event: "created",
    origin: "chat",
    link: `/journey/${INTENT}`,
  }),
  item({
    kind: "memory",
    id: PERSONAL,
    title: "Takvimden öğrenilen",
    personal: true,
    state: "forgotten",
    actions: ["restore"],
  }),
];

type Handler = (init?: RequestInit) => Response;
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function stub(routes: Record<string, Handler>) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url}`;
    const handler = routes[key];
    if (!handler) throw new Error(`Unexpected fetch ${key}`);
    return handler(init);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const calls = (fetchMock: ReturnType<typeof stub>, method: string) =>
  fetchMock.mock.calls.filter(([, init]) => ((init as RequestInit)?.method ?? "GET") === method);

afterEach(() => vi.unstubAllGlobals());

describe("JourneyView (Phase 18 D7)", () => {
  it("lists every kind with its origin, the personal badge and the right actions", async () => {
    stub({ "GET /api/journey": () => json({ items: ITEMS, next: null }) });
    renderWithClient(<JourneyView />);

    const skill = await screen.findByTestId(`journey-skill-${SKILL_VERSION}`);
    expect(within(skill).getByRole("link", { name: "haftalik-rapor" })).toHaveAttribute(
      "href",
      `/skills/${SKILL}`,
    );
    expect(skill).toHaveTextContent(copy.origins.experience!);
    expect(within(skill).getByRole("link", { name: copy.editInSkills })).toHaveAttribute(
      "href",
      `/skills/${SKILL}`,
    );

    const intent = screen.getByTestId(`journey-intent-${INTENT}`);
    expect(within(intent).getByRole("link", { name: "Rapor bitince" })).toHaveAttribute(
      "href",
      `/journey/${INTENT}`,
    );

    const personal = screen.getByTestId(`journey-memory-${PERSONAL}`);
    expect(within(personal).getByText(copy.personal)).toBeInTheDocument();
    expect(within(personal).getByRole("button", { name: `${copy.restore}: Takvimden öğrenilen` }))
      .toBeInTheDocument();
    expect(within(personal).queryByRole("button", { name: /Unut/ })).toBeNull();
    // No bulk action anywhere.
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("forgets one item only after the dialog naming it is confirmed", async () => {
    const fetchMock = stub({
      "GET /api/journey": () => json({ items: ITEMS, next: null }),
      [`POST /api/journey/fact/${FACT}/forget`]: () =>
        json({ ...ITEMS[2], state: "trashed", actions: ["restore"] }),
    });
    renderWithClient(<JourneyView />);
    const fact = await screen.findByTestId(`journey-fact-${FACT}`);

    await userEvent.click(
      within(fact).getByRole("button", { name: `${copy.forget}: API Hetzner'de çalışıyor` }),
    );
    const dialog = await findConfirmDialog();
    expect(dialog).toHaveTextContent("API Hetzner'de çalışıyor");
    await cancelDialog();
    expect(calls(fetchMock, "POST")).toHaveLength(0);

    await userEvent.click(
      within(fact).getByRole("button", { name: `${copy.forget}: API Hetzner'de çalışıyor` }),
    );
    await confirmInDialog(copy.forgetConfirm);
    await waitFor(() => expect(calls(fetchMock, "POST")).toHaveLength(1));
    expect(calls(fetchMock, "POST")[0]![0]).toBe(`/api/journey/fact/${FACT}/forget`);
    expect(calls(fetchMock, "DELETE")).toHaveLength(0);
  });

  it("restores a forgotten item without a dialog", async () => {
    const fetchMock = stub({
      "GET /api/journey": () => json({ items: ITEMS, next: null }),
      [`POST /api/journey/memory/${PERSONAL}/restore`]: () =>
        json({ ...ITEMS[4], state: "active", actions: ["edit", "forget"] }),
    });
    renderWithClient(<JourneyView />);
    const row = await screen.findByTestId(`journey-memory-${PERSONAL}`);
    await userEvent.click(
      within(row).getByRole("button", { name: `${copy.restore}: Takvimden öğrenilen` }),
    );
    await waitFor(() =>
      expect(calls(fetchMock, "POST").map(([url]) => url)).toEqual([
        `/api/journey/memory/${PERSONAL}/restore`,
      ]),
    );
  });

  it("filters by kind chip and searches titles", async () => {
    const fetchMock = stub({
      "GET /api/journey": () => json({ items: ITEMS, next: null }),
      "GET /api/journey?kind=intent": () => json({ items: [ITEMS[3]], next: null }),
      "GET /api/journey?kind=intent&q=rapor": () => json({ items: [ITEMS[3]], next: null }),
      "GET /api/journey?kind=intent&q=rapo": () => json({ items: [], next: null }),
      "GET /api/journey?kind=intent&q=rap": () => json({ items: [], next: null }),
      "GET /api/journey?kind=intent&q=ra": () => json({ items: [], next: null }),
      "GET /api/journey?kind=intent&q=r": () => json({ items: [], next: null }),
    });
    renderWithClient(<JourneyView />);
    await screen.findByTestId(`journey-skill-${SKILL_VERSION}`);
    const chip = screen.getByRole("button", { name: copy.kinds.intent });
    await userEvent.click(chip);
    expect(chip).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(screen.queryByTestId(`journey-skill-${SKILL_VERSION}`)).toBeNull());
    await userEvent.type(screen.getByRole("searchbox", { name: copy.search }), "rapor");
    await screen.findByTestId(`journey-intent-${INTENT}`);
    const urls = fetchMock.mock.calls.map(([url]) => url);
    expect(urls).toContain("/api/journey?kind=intent&q=rapor");
  });

  it("loads older pages with the cursor", async () => {
    stub({
      "GET /api/journey": () => json({ items: [ITEMS[0]], next: "2026-12-05T10:00:00+00:00|skill|x" }),
      "GET /api/journey?before=2026-12-05T10%3A00%3A00%2B00%3A00%7Cskill%7Cx": () =>
        json({ items: [ITEMS[1]], next: null }),
    });
    renderWithClient(<JourneyView />);
    await screen.findByTestId(`journey-skill-${SKILL_VERSION}`);
    await userEvent.click(screen.getByRole("button", { name: copy.loadMore }));
    await screen.findByTestId(`journey-memory-${MEMORY}`);
    expect(screen.queryByRole("button", { name: copy.loadMore })).toBeNull();
  });

  it("edits a memory through the journey endpoint with its content", async () => {
    const fetchMock = stub({
      "GET /api/journey": () => json({ items: ITEMS, next: null }),
      [`GET /api/journey/memory/${MEMORY}`]: () =>
        json({ ...ITEMS[1], content: "Şekersiz, sütsüz." }),
      [`PATCH /api/journey/memory/${MEMORY}`]: () => json({ ...ITEMS[1], title: "Kahve: sade" }),
    });
    renderWithClient(<JourneyView />);
    const row = await screen.findByTestId(`journey-memory-${MEMORY}`);
    await userEvent.click(
      within(row).getByRole("button", { name: `${copy.edit}: Kahveyi sade içerim` }),
    );
    const content = await screen.findByLabelText(copy.fields.content);
    await waitFor(() => expect(content).toHaveValue("Şekersiz, sütsüz."));
    const title = screen.getByLabelText(copy.fields.title);
    await userEvent.clear(title);
    await userEvent.type(title, "Kahve: sade");
    await userEvent.click(screen.getByRole("button", { name: copy.save }));
    await waitFor(() => expect(calls(fetchMock, "PATCH")).toHaveLength(1));
    const [, init] = calls(fetchMock, "PATCH")[0]!;
    expect(JSON.parse((init as RequestInit).body as string)).toEqual({
      title: "Kahve: sade",
      content: "Şekersiz, sütsüz.",
    });
  });

  it("creates a standing intent from the kinds API (subject labels as text)", async () => {
    const fetchMock = stub({
      "GET /api/journey": () => json({ items: [], next: null }),
      "GET /api/intents/kinds": () =>
        json({
          kinds: [
            {
              event_kind: "tasks.completed",
              label: "Görev tamamlanınca",
              conditions: [],
              subjects: [{ id: "t1", label: "Görev: <b>Raporu bitir</b>" }],
            },
            {
              event_kind: "flows.run_finished",
              label: "Akış çalışması bitince",
              conditions: [
                { value: "status=succeeded", label: "başarılı" },
                { value: "status=failed", label: "başarısız" },
              ],
              subjects: [],
            },
          ],
        }),
      "POST /api/intents": () =>
        json(
          {
            id: INTENT,
            label: "Akış çalışması bitince (başarısız)",
            notices_enabled: false,
          },
          201,
        ),
    });
    renderWithClient(<JourneyView />);
    await screen.findByText(copy.empty);
    await userEvent.click(screen.getByRole("button", { name: copy.newIntent }));
    const subject = await screen.findByLabelText(copy.intentForm.subject);
    await waitFor(() =>
      expect(within(subject).getByRole("option", { name: "Görev: <b>Raporu bitir</b>" }))
        .toBeInTheDocument(),
    );
    expect(subject.querySelector("b")).toBeNull();
    await userEvent.selectOptions(
      screen.getByLabelText(copy.intentForm.kind),
      "flows.run_finished",
    );
    await userEvent.selectOptions(screen.getByLabelText(copy.intentForm.condition), "status=failed");
    await userEvent.click(screen.getByRole("button", { name: copy.intentForm.create }));
    await waitFor(() => expect(calls(fetchMock, "POST")).toHaveLength(1));
    const [, init] = calls(fetchMock, "POST")[0]!;
    expect(JSON.parse((init as RequestInit).body as string)).toEqual({
      event_kind: "flows.run_finished",
      subject: "",
      condition: "status=failed",
      label: "",
      ttl_hours: 168,
    });
    expect(await screen.findByText(copy.noDelivery)).toBeInTheDocument();
    // The form never reaches the apps that own the subjects.
    const urls = fetchMock.mock.calls.map(([url]) => String(url));
    expect(urls.some((url) => /\/api\/(tasks|approvals|flows|harness|nodes)/.test(url))).toBe(
      false,
    );
  });
});
