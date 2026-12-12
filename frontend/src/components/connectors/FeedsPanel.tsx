"use client";

import { useCallback, useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api-client";
import { addFeed, fetchFeeds, trashFeed, type Feed } from "@/lib/api/feeds";

const NAME_RE = /^[a-z][a-z0-9_]{0,63}$/;

/**
 * "Beslemeler" (Phase 15 D4): the RSS/Atom feeds Friday may read, by
 * name. Only the owner adds a URL here; chat and flows can only name one.
 * https only, a public host (checked on save and on every fetch).
 */
export function FeedsPanel({ workspaceId }: { workspaceId: string }) {
  const [rows, setRows] = useState<Feed[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");

  const load = useCallback(async () => {
    try {
      setRows((await fetchFeeds(workspaceId)).results);
    } catch (err) {
      setError(errorMessage(err, "Beslemeler yüklenemedi."));
    }
  }, [workspaceId]);

  /* eslint-disable react-hooks/set-state-in-effect -- fetch-on-mount */
  useEffect(() => {
    void load();
  }, [load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  async function add() {
    setBusy(true);
    setError(null);
    try {
      await addFeed(workspaceId, { name, url: url.trim() });
      setName("");
      setUrl("");
      await load();
    } catch (err) {
      setError(errorMessage(err, "Besleme eklenemedi. Adres https olmalı ve herkese açık bir siteye gitmeli."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="flex flex-col gap-3" aria-labelledby="feeds-heading" data-testid="feeds-panel">
      <div className="flex flex-col gap-1">
        <h2 id="feeds-heading" className="text-lg font-medium tracking-tight">
          Beslemeler
        </h2>
        <p className="text-sm text-muted-foreground">
          Friday&apos;in okuyabileceği RSS/Atom beslemeleri. Sohbet ve akışlar yalnızca buradaki bir adı
          kullanabilir; yeni bir adres ekleyemez.
        </p>
      </div>
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {rows && rows.length === 0 ? <p className="text-sm text-muted-foreground">Henüz besleme yok.</p> : null}
      {rows && rows.length > 0 ? (
        <ul className="flex flex-col gap-2" aria-label="Beslemeler">
          {rows.map((row) => (
            <li
              key={row.id}
              data-testid={`feed-${row.id}`}
              className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm"
            >
              <span className="flex min-w-0 flex-col">
                <code className="font-mono text-xs">{row.name}</code>
                <span className="truncate text-xs text-muted-foreground">{row.url}</span>
              </span>
              <ConfirmDialog
                trigger={
                  <Button type="button" size="sm" variant="ghost">
                    Sil
                  </Button>
                }
                title="Besleme çöp kutusuna taşınsın mı?"
                description={`${row.name} artık okunmaz. Çöp kutusundan geri yükleyebilirsin.`}
                confirmLabel="Çöp kutusuna taşı"
                errorFallback="Besleme silinemedi."
                onConfirm={async () => {
                  await trashFeed(row.id);
                  await load();
                }}
              />
            </li>
          ))}
        </ul>
      ) : null}
      {rows ? (
        <form
          className="grid gap-3 rounded-lg border p-3 sm:grid-cols-[1fr_2fr_auto] sm:items-end"
          onSubmit={(event) => {
            event.preventDefault();
            void add();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="feed-name">Ad</Label>
            <Input
              id="feed-name"
              value={name}
              maxLength={64}
              placeholder="haberler"
              disabled={busy}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="feed-url">Adres</Label>
            <Input
              id="feed-url"
              type="url"
              value={url}
              placeholder="https://ornek.com/feed.xml"
              disabled={busy}
              onChange={(event) => setUrl(event.target.value)}
            />
          </div>
          <Button type="submit" disabled={busy || !NAME_RE.test(name) || !url.trim().startsWith("https://")}>
            Ekle
          </Button>
        </form>
      ) : null}
    </section>
  );
}
