"use client";

import { ApiError, apiFetch, apiGetJson, apiPutJson } from "@/lib/api-client";

/**
 * The voice catalogue and the owner's voice choice (Phase 19 D8) over the
 * same-origin BFF routes (`/api/voice/voices`, `/api/voice/preferences`,
 * `/api/voice/voices/preview` -> backend `/api/v1/voice/...`). Owner, web
 * session only on the backend. A choice can only pick a row the backend
 * offers; the gateway re-checks it on every spoken sentence.
 */

export interface VoiceOption {
  provider: string;
  label: string;
  model_id: string;
  language: string;
  locality: "local" | "cloud";
  metered: boolean;
  price_per_mchar: string;
  /** Closed voice-id list ([] = the row's one voice). */
  voices: string[];
  routed: boolean;
}

export interface VoicePreference {
  provider: string;
  voice: string;
  /** False when the chosen row can no longer serve (the route serves meanwhile). */
  eligible: boolean;
}

export interface VoiceLanguage {
  language: string;
  route: string;
  preference: VoicePreference | null;
  voices: VoiceOption[];
}

export interface VoiceCatalogue {
  workspace: string;
  languages: VoiceLanguage[];
}

export const LANGUAGE_LABELS: Record<string, string> = { tr: "Türkçe", en: "İngilizce" };

export function languageLabel(language: string): string {
  return LANGUAGE_LABELS[language] ?? language;
}

export function fetchVoiceCatalogue(): Promise<VoiceCatalogue> {
  return apiGetJson("/api/voice/voices");
}

export function saveVoicePreference(language: string, provider: string, voice = ""): Promise<VoiceCatalogue> {
  return apiPutJson("/api/voice/preferences", { language, provider, voice });
}

/** The language's fixed preview sentence as WAV bytes. */
export async function fetchVoicePreview(language: string, provider: string, voice = ""): Promise<ArrayBuffer> {
  const response = await apiFetch("/api/voice/voices/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ language, provider, voice }),
  });
  if (!response.ok) {
    throw new ApiError(response.status, await response.json().catch(() => ({})));
  }
  if (!(response.headers.get("content-type") ?? "").startsWith("audio/wav")) {
    throw new ApiError(502, { code: "voice.tts_failed" });
  }
  return response.arrayBuffer();
}

/** Plays WAV bytes once (a blob URL, released when playback ends). */
export async function playWav(bytes: ArrayBuffer): Promise<void> {
  const url = URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
  const audio = new Audio(url);
  const release = () => URL.revokeObjectURL(url);
  audio.addEventListener("ended", release, { once: true });
  audio.addEventListener("error", release, { once: true });
  try {
    await audio.play();
  } catch (err) {
    release();
    throw err;
  }
}

/** The select's value for one option: `<provider>` or `<provider>|<voice>`. */
export function optionValue(provider: string, voice = ""): string {
  return voice ? `${provider}|${voice}` : provider;
}

export function parseOptionValue(value: string): { provider: string; voice: string } {
  const [provider = "", voice = ""] = value.split("|", 2);
  return { provider, voice };
}
