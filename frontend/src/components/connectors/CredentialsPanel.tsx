"use client";

import { useCallback, useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api-client";
import {
  KIND_LABELS,
  createCredential,
  fetchCredentials,
  rotateCredential,
  trashCredential,
  type Credential,
  type CredentialKind,
  type CredentialList,
} from "@/lib/api/credentials";
import { formatDateTime, formatRelativeTime } from "@/lib/format/relative-time";

const NAME_RE = /^[a-z][a-z0-9_]{0,63}$/;

/**
 * "Kimlik bilgileri" (Phase 15 D2): secrets the owner stores for one
 * connector. A value is typed once (create or "Yenile") and never shown
 * again -- the row keeps at most a 4-character hint. Deleting moves it to
 * the trash (restorable on /trash). Values live only in component state
 * until sent and are cleared right after.
 */
export function CredentialsPanel({ workspaceId }: { workspaceId: string }) {
  const [data, setData] = useState<CredentialList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [connector, setConnector] = useState("");
  const [name, setName] = useState("");
  const [kind, setKind] = useState<CredentialKind>("bearer");
  const [value, setValue] = useState("");

  const load = useCallback(async () => {
    try {
      setData(await fetchCredentials(workspaceId));
    } catch (err) {
      setError(errorMessage(err, "Kimlik bilgileri yüklenemedi."));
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
    setNotice(null);
    try {
      const target = connector || data?.connectors[0] || "";
      await createCredential(workspaceId, { connector: target, name, kind, value });
      setValue("");
      setName("");
      setNotice("Kaydedildi. Değer bir daha gösterilmeyecek.");
      await load();
    } catch (err) {
      setError(errorMessage(err, "Kimlik bilgisi kaydedilemedi."));
    } finally {
      setBusy(false);
    }
  }

  const connectors = data?.connectors ?? [];
  const selectedConnector = connector || connectors[0] || "";
  const nameOk = NAME_RE.test(name);

  return (
    <section className="flex flex-col gap-3" aria-labelledby="credentials-heading" data-testid="credentials-panel">
      <div className="flex flex-col gap-1">
        <h2 id="credentials-heading" className="text-lg font-medium tracking-tight">
          Kimlik bilgileri
        </h2>
        <p className="text-sm text-muted-foreground">
          Bir bağlayıcının kullanacağı API anahtarları ve token&apos;lar. Değer şifreli saklanır, yalnızca
          o bağlayıcının çağrısında açılır ve sana bir daha gösterilmez.
        </p>
      </div>
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {notice ? (
        <Alert>
          <AlertDescription>{notice}</AlertDescription>
        </Alert>
      ) : null}
      {data && !data.key_configured ? (
        <Alert data-testid="credentials-no-key">
          <AlertDescription>
            Sunucuda <code className="font-mono">FRIDAY_CREDENTIAL_KEY</code> tanımlı değil; kimlik bilgisi
            saklanamaz.
          </AlertDescription>
        </Alert>
      ) : null}
      {data && data.results.length === 0 ? (
        <p className="text-sm text-muted-foreground">Henüz kimlik bilgisi yok.</p>
      ) : null}
      {data && data.results.length > 0 ? (
        <ul className="flex flex-col gap-2" aria-label="Kimlik bilgileri">
          {data.results.map((row) => (
            <CredentialRow key={row.id} row={row} onChanged={load} />
          ))}
        </ul>
      ) : null}

      {data ? (
        <form
          className="grid gap-3 rounded-lg border p-3 sm:grid-cols-2"
          onSubmit={(event) => {
            event.preventDefault();
            void add();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="credential-connector">Bağlayıcı</Label>
            <select
              id="credential-connector"
              className="h-8 rounded-md border bg-background px-2 text-sm"
              value={selectedConnector}
              disabled={busy}
              onChange={(event) => setConnector(event.target.value)}
            >
              {connectors.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="credential-kind">Tür</Label>
            <select
              id="credential-kind"
              className="h-8 rounded-md border bg-background px-2 text-sm"
              value={kind}
              disabled={busy}
              onChange={(event) => setKind(event.target.value as CredentialKind)}
            >
              {(data.kinds.length ? data.kinds : (Object.keys(KIND_LABELS) as CredentialKind[])).map((item) => (
                <option key={item} value={item}>
                  {KIND_LABELS[item] ?? item}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="credential-name">Ad</Label>
            <Input
              id="credential-name"
              value={name}
              maxLength={64}
              placeholder="token"
              autoComplete="off"
              disabled={busy}
              onChange={(event) => setName(event.target.value)}
            />
            {name && !nameOk ? (
              <span className="text-xs text-danger">Küçük harf, rakam ve alt çizgi; harfle başlar.</span>
            ) : null}
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="credential-value">Değer</Label>
            <Input
              id="credential-value"
              type="password"
              value={value}
              autoComplete="new-password"
              spellCheck={false}
              disabled={busy}
              onChange={(event) => setValue(event.target.value)}
            />
          </div>
          <div className="sm:col-span-2">
            <Button
              type="submit"
              disabled={
                busy || !data.key_configured || !selectedConnector || !nameOk || !value.trim()
              }
            >
              Kaydet
            </Button>
          </div>
        </form>
      ) : null}
    </section>
  );
}

function CredentialRow({ row, onChanged }: { row: Credential; onChanged: () => Promise<void> }) {
  const [rotating, setRotating] = useState(false);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function rotate() {
    setBusy(true);
    setError(null);
    try {
      await rotateCredential(row.id, value);
      setValue("");
      setRotating(false);
      await onChanged();
    } catch (err) {
      setError(errorMessage(err, "Değer yenilenemedi."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="flex flex-col gap-2 rounded-md border px-3 py-2 text-sm" data-testid={`credential-${row.id}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="flex flex-wrap items-center gap-2">
          <code className="font-mono text-xs">
            {row.connector}.{row.name}
          </code>
          <span className="text-xs text-muted-foreground">{KIND_LABELS[row.kind] ?? row.kind}</span>
          {row.hint ? <span className="font-mono text-xs text-muted-foreground">…{row.hint}</span> : null}
        </span>
        <span className="flex items-center gap-2 text-xs text-muted-foreground">
          {row.last_used_at ? (
            <time dateTime={row.last_used_at} title={formatDateTime(row.last_used_at)}>
              son kullanım {formatRelativeTime(row.last_used_at)}
            </time>
          ) : (
            <span>hiç kullanılmadı</span>
          )}
          <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => setRotating((v) => !v)}>
            Yenile
          </Button>
          <ConfirmDialog
            trigger={
              <Button type="button" size="sm" variant="ghost" disabled={busy}>
                Sil
              </Button>
            }
            title="Kimlik bilgisi çöp kutusuna taşınsın mı?"
            description={`${row.connector}.${row.name} hemen kullanılamaz olur. Çöp kutusundan geri yükleyebilirsin; süre dolunca kalıcı olarak silinir.`}
            confirmLabel="Çöp kutusuna taşı"
            errorFallback="Kimlik bilgisi silinemedi."
            onConfirm={async () => {
              await trashCredential(row.id);
              await onChanged();
            }}
          />
        </span>
      </div>
      {rotating ? (
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void rotate();
          }}
        >
          <div className="flex min-w-48 flex-1 flex-col gap-1.5">
            <Label htmlFor={`rotate-${row.id}`}>Yeni değer</Label>
            <Input
              id={`rotate-${row.id}`}
              type="password"
              value={value}
              autoComplete="new-password"
              spellCheck={false}
              disabled={busy}
              onChange={(event) => setValue(event.target.value)}
            />
          </div>
          <Button type="submit" size="sm" disabled={busy || !value.trim()}>
            Değeri değiştir
          </Button>
        </form>
      ) : null}
      {error ? <p className="text-xs text-danger">{error}</p> : null}
    </li>
  );
}
