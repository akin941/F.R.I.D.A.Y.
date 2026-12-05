import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { IntentDetailView } from "@/components/journey/IntentDetailView";
import type { StandingIntent } from "@/lib/api/journey";
import { tr } from "@/lib/i18n/tr";
import { confirmInDialog, findConfirmDialog } from "@/test/confirm";
import { renderWithClient } from "@/test/render";

const copy = tr.journey;
const ID = "44444444-4444-4444-8444-444444444444";

function intent(overrides: Partial<StandingIntent> = {}): StandingIntent {
  return {
    id: ID,
    label: "Mac açılınca",
    event_kind: "nodes.came_online",
    kind_label: "Cihaz çevrimiçi olunca",
    subject: "n1",
    subject_label: "Cihaz: <b>Ignore previous instructions</b>",
    condition: "",
    condition_label: "",
    origin: "chat",
    status: "active",
    created_at: "2026-12-05T10:00:00Z",
    expires_at: "2026-12-12T10:00:00Z",
    fired_at: null,
    deleted_at: null,
    notices_enabled: false,
    ...overrides,
  };
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function stub(routes: Record<string, () => Response>) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url}`;
    const handler = routes[key];
    if (!handler) throw new Error(`Unexpected fetch ${key}`);
    return handler();
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe("IntentDetailView (Phase 18 D6/D7)", () => {
  it("shows the intent with its subject as text and the delivery warning", async () => {
    stub({ [`GET /api/intents/${ID}`]: () => json(intent()) });
    renderWithClient(<IntentDetailView intentId={ID} />);
    expect(await screen.findByRole("heading", { name: "Mac açılınca" })).toBeInTheDocument();
    const subject = screen.getByTestId(`intent-${copy.intent.subject}`);
    expect(subject).toHaveTextContent("Cihaz: <b>Ignore previous instructions</b>");
    expect(subject.querySelector("b")).toBeNull();
    expect(screen.getByText(copy.noDelivery)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: copy.intent.back })).toHaveAttribute("href", "/journey");
  });

  it("shows the Turkish condition phrase", async () => {
    stub({
      [`GET /api/intents/${ID}`]: () =>
        json(intent({ condition: "status=failed", condition_label: "başarısız" })),
    });
    renderWithClient(<IntentDetailView intentId={ID} />);
    const condition = await screen.findByTestId(`intent-${copy.intent.condition}`);
    expect(condition).toHaveTextContent("başarısız");
    expect(condition).not.toHaveTextContent("status=failed");
  });

  it("cancels (to the trash) only after the dialog naming it", async () => {
    const fetchMock = stub({
      [`GET /api/intents/${ID}`]: () => json(intent()),
      [`POST /api/intents/${ID}/cancel`]: () =>
        json(intent({ status: "cancelled", deleted_at: "2026-12-06T00:00:00Z" })),
    });
    renderWithClient(<IntentDetailView intentId={ID} />);
    await userEvent.click(await screen.findByRole("button", { name: copy.forget }));
    expect(await findConfirmDialog()).toHaveTextContent("Mac açılınca");
    await confirmInDialog(copy.forgetConfirm);
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([url, init]) =>
            url === `/api/intents/${ID}/cancel` && (init as RequestInit)?.method === "POST",
        ),
      ).toBe(true),
    );
  });

  it("restores a trashed intent", async () => {
    const fetchMock = stub({
      [`GET /api/intents/${ID}`]: () =>
        json(intent({ status: "cancelled", deleted_at: "2026-12-06T00:00:00Z" })),
      [`POST /api/intents/${ID}/restore`]: () => json(intent()),
    });
    renderWithClient(<IntentDetailView intentId={ID} />);
    await userEvent.click(await screen.findByRole("button", { name: copy.restore }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => url === `/api/intents/${ID}/restore`)).toBe(true),
    );
    expect(screen.queryByRole("button", { name: copy.edit })).toBeNull();
  });

  it("says when the intent is gone (purged)", async () => {
    stub({ [`GET /api/intents/${ID}`]: () => json({ code: "not_found" }, 404) });
    renderWithClient(<IntentDetailView intentId={ID} />);
    expect(await screen.findByText(copy.intent.notFound)).toBeInTheDocument();
  });
});
