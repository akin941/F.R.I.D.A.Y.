"use client";

import { useCallback, useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { errorMessage } from "@/lib/api-client";
import {
  fetchVoiceCatalogue,
  fetchVoicePreview,
  languageLabel,
  optionValue,
  parseOptionValue,
  playWav,
  saveVoicePreference,
  type VoiceCatalogue,
  type VoiceLanguage,
  type VoiceOption,
} from "@/lib/api/voice-settings";
import { cn } from "@/lib/utils";

const NATIVE_SELECT =
  "h-9 w-full min-w-0 rounded-lg border border-input bg-background px-2 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50";

function optionText(option: VoiceOption, voice = ""): string {
  const where = option.locality === "local" ? "yerel" : option.metered ? "bulut, ücretli" : "bulut";
  const name = voice ? `${option.label} — ${voice}` : option.label;
  return `${name} (${where})`;
}

/** Every selectable value of one language: a row, or a row + voice id. */
function choices(entry: VoiceLanguage): { value: string; text: string }[] {
  return entry.voices.flatMap((option) =>
    option.voices.length
      ? option.voices.map((voice) => ({ value: optionValue(option.provider, voice), text: optionText(option, voice) }))
      : [{ value: optionValue(option.provider), text: optionText(option) }],
  );
}

function savedValue(entry: VoiceLanguage): string {
  return entry.preference ? optionValue(entry.preference.provider, entry.preference.voice) : "";
}

/**
 * `/settings/voice` (Phase 19 D8): per language, the voices Friday may use
 * right now (only rows allowed to process personal data, so a cloud voice
 * appears only after the owner enabled it) -- choose one, or keep the
 * default route; "Dinle" speaks a fixed sample sentence with the selected
 * voice (one budgeted speech call). Owner, web session only: a spoken
 * request never changes a voice. A local voice never falls back to a cloud
 * one.
 */
export function VoiceSettings() {
  const [data, setData] = useState<VoiceCatalogue | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const catalogue = await fetchVoiceCatalogue();
      setData(catalogue);
      setDrafts(Object.fromEntries(catalogue.languages.map((entry) => [entry.language, savedValue(entry)])));
    } catch (err) {
      setError(errorMessage(err, "Sesler yüklenemedi."));
    }
  }, []);

  /* eslint-disable react-hooks/set-state-in-effect -- fetch on mount */
  useEffect(() => {
    void load();
  }, [load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  async function save(entry: VoiceLanguage) {
    const { provider, voice } = parseOptionValue(drafts[entry.language] ?? "");
    setBusy(entry.language);
    setError(null);
    setNotice(null);
    try {
      const catalogue = await saveVoicePreference(entry.language, provider, voice);
      setData(catalogue);
      setDrafts(Object.fromEntries(catalogue.languages.map((item) => [item.language, savedValue(item)])));
      setNotice(`${languageLabel(entry.language)} sesi kaydedildi.`);
    } catch (err) {
      setError(errorMessage(err, "Ses kaydedilemedi."));
    } finally {
      setBusy(null);
    }
  }

  async function preview(entry: VoiceLanguage) {
    const selected = parseOptionValue(drafts[entry.language] ?? "");
    // The default choice previews the route's row when it is on offer.
    const routed = entry.voices.some((option) => option.provider === entry.route);
    const provider = selected.provider || (routed ? entry.route : "");
    setBusy(entry.language);
    setError(null);
    setNotice(null);
    try {
      await playWav(await fetchVoicePreview(entry.language, provider, selected.voice));
    } catch (err) {
      setError(errorMessage(err, "Örnek ses çalınamadı."));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-4 p-6")} data-testid="voice-settings">
      <PageHeader
        title="Konuşma sesi"
        description={
          "Friday'in her dilde hangi sesle konuşacağını seç. Yalnızca kişisel veriyi işlemesine izin " +
          "verdiğin sesler listelenir; yerel bir ses hiçbir zaman buluta düşmez. Bu ayar yalnızca " +
          "buradan değişir; sesli bir komut onu değiştiremez."
        }
      />
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {notice ? (
        <p role="status" className="text-sm text-muted-foreground">
          {notice}
        </p>
      ) : null}
      {data === null && !error ? <p className="text-sm text-muted-foreground">Yükleniyor…</p> : null}
      {data?.languages.map((entry) => {
        const selectId = `voice-${entry.language}`;
        const draft = drafts[entry.language] ?? "";
        const dirty = draft !== savedValue(entry);
        const working = busy === entry.language;
        const stale = entry.preference !== null && !entry.preference.eligible;
        return (
          <Card key={entry.language} data-testid={`voice-language-${entry.language}`}>
            <CardHeader>
              <CardTitle className="text-base">{languageLabel(entry.language)}</CardTitle>
            </CardHeader>
            <CardContent className="flex flex-col gap-3">
              {stale ? (
                <p className="text-sm text-amber-700 dark:text-amber-400">
                  Seçtiğin ses şu an kullanılamıyor; varsayılan yönlendirme kullanılıyor.
                </p>
              ) : null}
              <label htmlFor={selectId} className="text-sm font-medium">
                {languageLabel(entry.language)} konuşma sesi
              </label>
              <select
                id={selectId}
                className={NATIVE_SELECT}
                value={draft}
                disabled={busy !== null}
                onChange={(event) => setDrafts((prev) => ({ ...prev, [entry.language]: event.target.value }))}
              >
                <option value="">Varsayılan{entry.route ? ` (${entry.route})` : ""}</option>
                {stale && entry.preference ? (
                  <option value={savedValue(entry)} disabled>
                    {entry.preference.provider} (kullanılamıyor)
                  </option>
                ) : null}
                {choices(entry).map((choice) => (
                  <option key={choice.value} value={choice.value}>
                    {choice.text}
                  </option>
                ))}
              </select>
              <div className="flex gap-2">
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy !== null || entry.voices.length === 0}
                  onClick={() => void preview(entry)}
                  aria-label={`${languageLabel(entry.language)} sesini dinle`}
                >
                  {working ? "…" : "Dinle"}
                </Button>
                <Button type="button" disabled={busy !== null || !dirty} onClick={() => void save(entry)}>
                  Kaydet
                </Button>
              </div>
              {entry.voices.length === 0 ? (
                <p className="text-sm text-muted-foreground">Bu dil için kullanılabilir ses yok.</p>
              ) : null}
            </CardContent>
          </Card>
        );
      })}
    </div>
  );
}
