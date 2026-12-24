"use client";

import { useCallback, useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api-client";
import { addBrowserHost, fetchBrowserHosts, trashBrowserHost, type BrowserHost } from "@/lib/api/browser";

// A DNS name with a dot (no scheme, port, path or IP); the backend re-checks.
const HOST_RE = /^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;

/**
 * "Tarayıcı izin listesi" (Phase 17 D4): the only sites Friday's browser may
 * open. Only the owner adds a host here; chat, flows and pages cannot. The
 * egress proxy refuses every other host, subresources included.
 */
export function BrowserHostsPanel({ workspaceId }: { workspaceId: string }) {
  const [rows, setRows] = useState<BrowserHost[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [host, setHost] = useState("");
  const [subdomains, setSubdomains] = useState(false);

  const load = useCallback(async () => {
    try {
      setRows((await fetchBrowserHosts(workspaceId)).results);
    } catch (err) {
      setError(errorMessage(err, "İzin listesi yüklenemedi."));
    }
  }, [workspaceId]);

  /* eslint-disable react-hooks/set-state-in-effect -- fetch-on-mount */
  useEffect(() => {
    void load();
  }, [load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const normalized = host.trim().toLowerCase().replace(/\.$/, "");

  async function add() {
    setBusy(true);
    setError(null);
    try {
      await addBrowserHost(workspaceId, { host: normalized, include_subdomains: subdomains });
      setHost("");
      setSubdomains(false);
      await load();
    } catch (err) {
      setError(errorMessage(err, "Site eklenemedi. Yalnızca bir alan adı yaz (ör. ornek.com)."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="flex flex-col gap-3" aria-labelledby="browser-hosts-heading" data-testid="browser-hosts-panel">
      <div className="flex flex-col gap-1">
        <h2 id="browser-hosts-heading" className="text-lg font-medium tracking-tight">
          Tarayıcı izin listesi
        </h2>
        <p className="text-sm text-muted-foreground">
          Friday&apos;in tarayıcısı yalnızca buradaki siteleri açabilir; başka her siteye giden istek (sayfanın
          içindeki görseller ve betikler dahil) engellenir. Sohbet ve sayfalar bu listeye site ekleyemez.
        </p>
      </div>
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {rows && rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">Henüz site yok: tarayıcı hiçbir sayfayı açmaz.</p>
      ) : null}
      {rows && rows.length > 0 ? (
        <ul className="flex flex-col gap-2" aria-label="İzinli siteler">
          {rows.map((row) => (
            <li
              key={row.id}
              data-testid={`browser-host-${row.id}`}
              className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm"
            >
              <span className="flex min-w-0 flex-col">
                <code className="truncate font-mono text-xs">{row.host}</code>
                <span className="text-xs text-muted-foreground">
                  {row.include_subdomains ? "alt alan adları dahil" : "yalnızca bu alan adı"}
                </span>
              </span>
              <ConfirmDialog
                trigger={
                  <Button type="button" size="sm" variant="ghost">
                    Sil
                  </Button>
                }
                title="Site çöp kutusuna taşınsın mı?"
                description={`${row.host} artık tarayıcıda açılmaz. Çöp kutusundan geri yükleyebilirsin.`}
                confirmLabel="Çöp kutusuna taşı"
                errorFallback="Site silinemedi."
                onConfirm={async () => {
                  await trashBrowserHost(row.id);
                  await load();
                }}
              />
            </li>
          ))}
        </ul>
      ) : null}
      {rows ? (
        <form
          className="grid gap-3 rounded-lg border p-3 sm:grid-cols-[2fr_auto_auto] sm:items-end"
          onSubmit={(event) => {
            event.preventDefault();
            void add();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="browser-host">Alan adı</Label>
            <Input
              id="browser-host"
              value={host}
              maxLength={253}
              placeholder="ornek.com"
              autoComplete="off"
              spellCheck={false}
              disabled={busy}
              onChange={(event) => setHost(event.target.value)}
            />
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={subdomains}
              disabled={busy}
              onChange={(event) => setSubdomains(event.target.checked)}
            />
            Alt alan adları da
          </label>
          <Button type="submit" disabled={busy || !HOST_RE.test(normalized)}>
            Ekle
          </Button>
        </form>
      ) : null}
    </section>
  );
}
