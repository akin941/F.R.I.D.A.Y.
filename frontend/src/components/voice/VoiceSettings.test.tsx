import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const playWav = vi.fn<(bytes: ArrayBuffer) => Promise<void>>(async () => undefined);
vi.mock("@/lib/api/voice-settings", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/voice-settings")>();
  return { ...actual, playWav: (bytes: ArrayBuffer) => playWav(bytes) };
});

import { VoiceSettings } from "@/components/voice/VoiceSettings";

type Handler = (init?: RequestInit) => Response;

function stub(routes: Record<string, Handler | Handler[]>) {
  const calls: { url: string; method: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null });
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
const wav = () =>
  new Response(new Uint8Array([0x52, 0x49, 0x46, 0x46]), { status: 200, headers: { "content-type": "audio/wav" } });

const LOCAL = {
  provider: "voice-tts-local",
  label: "tr_TR-dfki-medium",
  model_id: "speaches-ai/piper-tr_TR-dfki-medium",
  language: "tr",
  locality: "local",
  metered: false,
  price_per_mchar: "0",
  voices: [],
  routed: true,
};
const ALT = { ...LOCAL, provider: "voice-tts-tr-alt", label: "tr_TR-fahrettin-medium", routed: false };
const CLOUD = {
  ...LOCAL,
  provider: "openrouter-tts",
  label: "gpt-4o-mini-tts",
  language: "",
  locality: "cloud",
  metered: true,
  price_per_mchar: "12",
  voices: ["alloy", "nova"],
  routed: false,
};

function catalogue(preference: { provider: string; voice: string; eligible: boolean } | null = null) {
  return {
    workspace: "w1",
    languages: [
      { language: "en", route: "", preference: null, voices: [] },
      { language: "tr", route: "voice-tts-local", preference, voices: [LOCAL, ALT, CLOUD] },
    ],
  };
}

const LIST = "GET /api/voice/voices";

afterEach(() => {
  vi.unstubAllGlobals();
  playWav.mockClear();
});

describe("VoiceSettings", () => {
  it("lists the offered voices per language with locality", async () => {
    stub({ [LIST]: json(catalogue()) });
    render(<VoiceSettings />);
    const card = await screen.findByTestId("voice-language-tr");
    const select = within(card).getByLabelText("Türkçe konuşma sesi") as HTMLSelectElement;
    const texts = Array.from(select.options).map((o) => o.text);
    expect(texts).toEqual([
      "Varsayılan (voice-tts-local)",
      "tr_TR-dfki-medium (yerel)",
      "tr_TR-fahrettin-medium (yerel)",
      "gpt-4o-mini-tts — alloy (bulut, ücretli)",
      "gpt-4o-mini-tts — nova (bulut, ücretli)",
    ]);
    expect(select.value).toBe("");
    expect(within(card).getByRole("button", { name: "Kaydet" })).toBeDisabled();
    const en = screen.getByTestId("voice-language-en");
    expect(within(en).getByText("Bu dil için kullanılabilir ses yok.")).toBeInTheDocument();
    expect(within(en).getByRole("button", { name: "İngilizce sesini dinle" })).toBeDisabled();
  });

  it("saves a choice with its voice id", async () => {
    const calls = stub({
      [LIST]: json(catalogue()),
      "PUT /api/voice/preferences": json(catalogue({ provider: "openrouter-tts", voice: "nova", eligible: true })),
    });
    render(<VoiceSettings />);
    const card = await screen.findByTestId("voice-language-tr");
    await userEvent.selectOptions(within(card).getByLabelText("Türkçe konuşma sesi"), "openrouter-tts|nova");
    await userEvent.click(within(card).getByRole("button", { name: "Kaydet" }));
    expect(await screen.findByText("Türkçe sesi kaydedildi.")).toBeInTheDocument();
    const put = calls.find((c) => c.method === "PUT");
    expect(put?.body).toEqual({ language: "tr", provider: "openrouter-tts", voice: "nova" });
    expect((within(card).getByLabelText("Türkçe konuşma sesi") as HTMLSelectElement).value).toBe(
      "openrouter-tts|nova",
    );
  });

  it("clears back to the default route", async () => {
    const calls = stub({
      [LIST]: json(catalogue({ provider: "voice-tts-tr-alt", voice: "", eligible: true })),
      "PUT /api/voice/preferences": json(catalogue()),
    });
    render(<VoiceSettings />);
    const card = await screen.findByTestId("voice-language-tr");
    const select = within(card).getByLabelText("Türkçe konuşma sesi") as HTMLSelectElement;
    expect(select.value).toBe("voice-tts-tr-alt");
    await userEvent.selectOptions(select, "");
    await userEvent.click(within(card).getByRole("button", { name: "Kaydet" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ language: "tr", provider: "", voice: "" });
  });

  it("previews the selected voice, and the route's row for the default", async () => {
    const calls = stub({ [LIST]: json(catalogue()), "POST /api/voice/voices/preview": wav });
    render(<VoiceSettings />);
    const card = await screen.findByTestId("voice-language-tr");
    const listen = within(card).getByRole("button", { name: "Türkçe sesini dinle" });
    await userEvent.click(listen);
    await waitFor(() => expect(playWav).toHaveBeenCalledTimes(1));
    await userEvent.selectOptions(within(card).getByLabelText("Türkçe konuşma sesi"), "voice-tts-tr-alt");
    await userEvent.click(listen);
    await waitFor(() => expect(playWav).toHaveBeenCalledTimes(2));
    const bodies = calls.filter((c) => c.method === "POST").map((c) => c.body);
    expect(bodies).toEqual([
      { language: "tr", provider: "voice-tts-local", voice: "" },
      { language: "tr", provider: "voice-tts-tr-alt", voice: "" },
    ]);
    // Previewing never saves.
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("shows an error when the preview fails", async () => {
    stub({
      [LIST]: json(catalogue()),
      "POST /api/voice/voices/preview": json({ code: "voice.budget_exceeded" }, 429),
    });
    render(<VoiceSettings />);
    const card = await screen.findByTestId("voice-language-tr");
    await userEvent.click(within(card).getByRole("button", { name: "Türkçe sesini dinle" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(playWav).not.toHaveBeenCalled();
  });

  it("flags a stale choice", async () => {
    stub({ [LIST]: json(catalogue({ provider: "gone-tts", voice: "", eligible: false })) });
    render(<VoiceSettings />);
    const card = await screen.findByTestId("voice-language-tr");
    expect(within(card).getByText(/şu an kullanılamıyor/)).toBeInTheDocument();
    expect(within(card).getByRole("option", { name: "gone-tts (kullanılamıyor)" })).toBeDisabled();
  });
});
