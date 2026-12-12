"use client";

import { useCallback, useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api-client";
import {
  CHANNEL_KINDS,
  CHANNEL_LABELS,
  approvePairing,
  createChannelAccount,
  denyPairing,
  fetchChannelAccounts,
  fetchChannelPeers,
  fetchPairingRequests,
  revokeChannelPeer,
  startEmailPairing,
  updateChannelAccount,
  type AccountChanges,
  type ChannelAccount,
  type ChannelKind,
  type ChannelPeer,
  type EmailIdle,
  type EmailPairingStart,
  type EmailSettings,
  type PairingMode,
  type PairingRequest,
  type SmtpSecurity,
} from "@/lib/api/channels";
import { formatDateTime } from "@/lib/format/relative-time";

const SELECT_CLASS =
  "h-9 rounded-md border border-input bg-background px-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

/**
 * "Sohbet kanalları" (Phase 16 D8, ADR-020): the owner's chat accounts,
 * pending pairing requests and paired senders. Owner-only, web-only (the
 * backend enforces it); the personal workspace only. A channel turn can
 * chat but never read a connector or decide a card, and a sender nobody
 * paired is never answered beyond a pairing notice.
 */
export function ChannelsPanel({ workspaceId }: { workspaceId: string }) {
  const [accounts, setAccounts] = useState<ChannelAccount[]>([]);
  const [requests, setRequests] = useState<PairingRequest[]>([]);
  const [peers, setPeers] = useState<ChannelPeer[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [newKind, setNewKind] = useState<ChannelKind | "">("");
  const [codes, setCodes] = useState<Record<string, string>>({});
  // D6: the email pairing code, shown once after the owner starts it.
  const [emailCode, setEmailCode] = useState<EmailPairingStart | null>(null);

  const load = useCallback(async () => {
    try {
      const [a, r, p] = await Promise.all([
        fetchChannelAccounts(workspaceId),
        fetchPairingRequests(workspaceId),
        fetchChannelPeers(workspaceId),
      ]);
      setAccounts(a);
      setRequests(r);
      setPeers(p);
    } catch (err) {
      setError(errorMessage(err, "Kanallar yüklenemedi."));
    } finally {
      setLoaded(true);
    }
  }, [workspaceId]);

  /* eslint-disable react-hooks/set-state-in-effect -- fetch-on-mount */
  useEffect(() => {
    void load();
  }, [load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  async function run(action: () => Promise<unknown>, fallback: string, done?: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await action();
      if (done) setNotice(done);
      await load();
    } catch (err) {
      setError(errorMessage(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  const missingKinds = CHANNEL_KINDS.filter((kind) => !accounts.some((a) => a.kind === kind));
  const selectedKind = newKind || missingKinds[0] || "";

  return (
    <section className="flex flex-col gap-3" aria-labelledby="channels-heading" data-testid="channels-panel">
      <div className="flex flex-col gap-1">
        <h2 id="channels-heading" className="text-lg font-medium tracking-tight">
          Sohbet kanalları
        </h2>
        <p className="text-sm text-muted-foreground">
          Friday&apos;ye Telegram, Discord, Slack, Signal ya da e-postadan yaz. Kanallar yalnızca
          dışarı bağlanır; bir kanal sohbet eder ama bağlayıcı okuyamaz, onay kartı açamaz ya da
          karar veremez. Tanımadığın bir gönderen yalnızca eşleşme kodunu görür. Gizli değerler
          (bot token, parola) kimlik bilgilerinde <code>channel_…</code> adıyla saklanır.
        </p>
      </div>

      {error ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {notice ? (
        <Alert role="status">
          <AlertDescription>{notice}</AlertDescription>
        </Alert>
      ) : null}

      <Card>
        <CardContent className="flex flex-col gap-3">
          <h3 className="text-sm font-medium">Hesaplar</h3>
          {loaded && accounts.length === 0 ? (
            <p className="text-sm text-muted-foreground">Henüz kanal hesabı yok.</p>
          ) : null}
          <ul className="flex flex-col gap-3">
            {accounts.map((account) => (
              <AccountRow
                key={account.id}
                account={account}
                busy={busy}
                onChange={(changes) =>
                  void run(() => updateChannelAccount(account.id, changes), "Hesap güncellenemedi.")
                }
                onSaveEmail={(email) =>
                  void run(
                    () => updateChannelAccount(account.id, { email }),
                    "E-posta ayarları kaydedilemedi.",
                    "E-posta ayarları kaydedildi.",
                  )
                }
                onStartEmailPairing={(address) =>
                  void run(
                    async () => setEmailCode(await startEmailPairing(account.id, address)),
                    "E-posta eşleşmesi başlatılamadı.",
                  )
                }
              />
            ))}
          </ul>
          {missingKinds.length > 0 ? (
            <div className="flex flex-wrap items-end gap-2">
              <div className="flex flex-col gap-1">
                <label htmlFor="channel-new-kind" className="text-sm font-medium">
                  Kanal
                </label>
                <select
                  id="channel-new-kind"
                  className={SELECT_CLASS}
                  value={selectedKind}
                  onChange={(event) => setNewKind(event.target.value as ChannelKind)}
                >
                  {missingKinds.map((kind) => (
                    <option key={kind} value={kind}>
                      {CHANNEL_LABELS[kind]}
                    </option>
                  ))}
                </select>
              </div>
              <Button
                disabled={busy || !selectedKind}
                onClick={() =>
                  void run(
                    () => createChannelAccount(workspaceId, selectedKind as ChannelKind),
                    "Hesap eklenemedi.",
                    "Hesap eklendi; açmadan önce kimlik bilgisini kaydet.",
                  )
                }
              >
                Hesap ekle
              </Button>
            </div>
          ) : null}
        </CardContent>
      </Card>

      <Card>
        <CardContent className="flex flex-col gap-3">
          <h3 className="text-sm font-medium">Bekleyen eşleşmeler</h3>
          {emailCode ? (
            <Alert role="status" data-testid="email-pairing-code">
              <AlertDescription>
                Bu kodu eşleştirdiğin adresten bir saat içinde e-postayla gönder (konu satırında ya
                da ilk satırda):{" "}
                <code className="rounded-md bg-muted px-1 py-0.5">{emailCode.code}</code>. Kod
                yalnızca şimdi gösteriliyor.
              </AlertDescription>
            </Alert>
          ) : null}
          {loaded && requests.length === 0 ? (
            <p className="text-sm text-muted-foreground">Bekleyen eşleşme isteği yok.</p>
          ) : null}
          <ul className="flex flex-col gap-3">
            {requests.map((request) => {
              const code = codes[request.id] ?? "";
              const inputId = `pairing-code-${request.id}`;
              return (
                <li key={request.id} className="flex flex-col gap-2 rounded-md border p-3" data-testid="pairing-request">
                  <p className="text-sm">
                    <span className="font-medium">{CHANNEL_LABELS[request.kind]}</span>
                    {" · "}
                    {request.display || "adsız gönderen"}
                    {" · "}
                    <span className="text-muted-foreground">
                      {formatDateTime(request.expires_at)} tarihine kadar
                    </span>
                  </p>
                  {request.kind === "email" ? (
                    <div className="flex flex-wrap items-center gap-2">
                      <p className="text-sm text-muted-foreground">
                        Kod bu adresten e-postayla gelince eşleşir; burada onaylanmaz.
                      </p>
                      <Button
                        variant="outline"
                        disabled={busy}
                        onClick={() => void run(() => denyPairing(request.id), "Eşleşme iptal edilemedi.")}
                      >
                        İptal et
                      </Button>
                    </div>
                  ) : request.code ? (
                    <p className="text-sm">
                      Sessiz mod: kodu gönderene sen ilet ve buraya yaz —{" "}
                      <code className="rounded-md bg-muted px-1 py-0.5">{request.code}</code>
                    </p>
                  ) : (
                    <p className="text-sm text-muted-foreground">Gönderenin gördüğü kodu yaz.</p>
                  )}
                  {request.kind === "email" ? null : (
                  <div className="flex flex-wrap items-end gap-2">
                    <div className="flex flex-col gap-1">
                      <label htmlFor={inputId} className="text-sm font-medium">
                        Eşleşme kodu
                      </label>
                      <Input
                        id={inputId}
                        autoComplete="off"
                        value={code}
                        maxLength={12}
                        onChange={(event) => setCodes((prev) => ({ ...prev, [request.id]: event.target.value }))}
                      />
                    </div>
                    <Button
                      disabled={busy || code.trim().length < 8}
                      onClick={() =>
                        void run(
                          () => approvePairing(request.id, code.trim()),
                          "Eşleşme onaylanamadı.",
                          "Gönderen eşleşti.",
                        )
                      }
                    >
                      Onayla
                    </Button>
                    <Button
                      variant="outline"
                      disabled={busy}
                      onClick={() => void run(() => denyPairing(request.id), "Eşleşme reddedilemedi.")}
                    >
                      Reddet
                    </Button>
                  </div>
                  )}
                </li>
              );
            })}
          </ul>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="flex flex-col gap-3">
          <h3 className="text-sm font-medium">Eşleşen gönderenler</h3>
          {loaded && peers.length === 0 ? (
            <p className="text-sm text-muted-foreground">Henüz eşleşen gönderen yok.</p>
          ) : null}
          <ul className="flex flex-col gap-2">
            {peers.map((peer) => (
              <li key={peer.id} className="flex flex-wrap items-center justify-between gap-2 text-sm" data-testid="channel-peer">
                <span>
                  <span className="font-medium">{CHANNEL_LABELS[peer.kind]}</span>
                  {" · "}
                  {peer.display || "adsız gönderen"}
                  {" · "}
                  <span className="text-muted-foreground">
                    {peer.revoked_at
                      ? `${formatDateTime(peer.revoked_at)} tarihinde kesildi`
                      : `${formatDateTime(peer.paired_at)} tarihinden beri`}
                  </span>
                </span>
                {peer.revoked_at ? null : (
                  <ConfirmDialog
                    trigger={
                      <Button variant="outline" size="sm" disabled={busy}>
                        Bağlantıyı kes
                      </Button>
                    }
                    title="Gönderenin bağlantısı kesilsin mi?"
                    description="Bu gönderen bundan sonra yanıt almaz. Sohbet geçmişi silinmez."
                    confirmLabel="Bağlantıyı kes"
                    busyLabel="Kesiliyor…"
                    errorFallback="Bağlantı kesilemedi."
                    onConfirm={async () => {
                      await revokeChannelPeer(peer.id);
                      await load();
                    }}
                  />
                )}
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>
    </section>
  );
}

function AccountRow({
  account,
  busy,
  onChange,
  onSaveEmail,
  onStartEmailPairing,
}: {
  account: ChannelAccount;
  busy: boolean;
  onChange: (changes: AccountChanges) => void;
  onSaveEmail: (email: EmailSettings) => void;
  onStartEmailPairing: (address: string) => void;
}) {
  const prefix = `channel-${account.id}`;
  const locked = account.pairing_locked_until && new Date(account.pairing_locked_until) > new Date();
  return (
    <li className="flex flex-col gap-2 rounded-md border p-3" data-testid="channel-account">
      <p className="text-sm font-medium">{CHANNEL_LABELS[account.kind]}</p>
      <div className="flex flex-wrap items-center gap-4 text-sm">
        <label className="flex items-center gap-2" htmlFor={`${prefix}-enabled`}>
          <input
            id={`${prefix}-enabled`}
            type="checkbox"
            checked={account.enabled}
            disabled={busy}
            onChange={(event) => onChange({ enabled: event.target.checked })}
          />
          Açık
        </label>
        <label className="flex items-center gap-2" htmlFor={`${prefix}-personal`}>
          <input
            id={`${prefix}-personal`}
            type="checkbox"
            checked={account.personal}
            disabled={busy}
            onChange={(event) => onChange({ personal: event.target.checked })}
          />
          Kişisel (hafıza ve bilgi tabanı kullanılır)
        </label>
        <label className="flex items-center gap-2" htmlFor={`${prefix}-mode`}>
          Eşleşme
          <select
            id={`${prefix}-mode`}
            className={SELECT_CLASS}
            value={account.pairing_mode}
            disabled={busy}
            onChange={(event) => onChange({ pairing_mode: event.target.value as PairingMode })}
          >
            <option value="reply">Kodu gönderene yaz</option>
            <option value="silent">Sessiz (kodu burada göster)</option>
          </select>
        </label>
      </div>
      <p className="text-xs text-muted-foreground">
        {account.personal
          ? "Kişisel: bu kanaldan gelen sohbet hafızanı ve bilgi tabanını görür."
          : "Kişisel değil: her tur boş bağlamla çalışır; hafıza, bilgi tabanı ve firma profili kullanılmaz."}
        {account.last_ok_at ? ` Son başarılı bağlantı: ${formatDateTime(account.last_ok_at)}.` : ""}
        {account.last_error ? ` Son hata: ${account.last_error}.` : ""}
      </p>
      {account.kind === "email" ? (
        <EmailSection
          account={account}
          busy={busy}
          onSave={onSaveEmail}
          onStartPairing={onStartEmailPairing}
        />
      ) : null}
      {locked ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>
            Çok fazla yanlış kod: eşleşme onayları {formatDateTime(account.pairing_locked_until!)} tarihine kadar kilitli.
          </AlertDescription>
        </Alert>
      ) : null}
    </li>
  );
}

const EMPTY_EMAIL: EmailSettings = {
  imap_host: "",
  imap_port: 993,
  username: "",
  address: "",
  folder: "INBOX",
  smtp_host: "",
  smtp_port: 465,
  smtp_security: "ssl",
  idle: "auto",
};

/**
 * D6: an email account's connection settings (no password: those are
 * `imap_password` / `smtp_password` under `channel_email` in the vault) and
 * owner-initiated pairing (the owner mails the shown code from the address).
 */
function EmailSection({
  account,
  busy,
  onSave,
  onStartPairing,
}: {
  account: ChannelAccount;
  busy: boolean;
  onSave: (email: EmailSettings) => void;
  onStartPairing: (address: string) => void;
}) {
  const [form, setForm] = useState<EmailSettings>(account.email ?? EMPTY_EMAIL);
  const [address, setAddress] = useState("");
  const prefix = `email-${account.id}`;
  const text = (field: keyof EmailSettings, label: string) => (
    <div className="flex flex-col gap-1">
      <label htmlFor={`${prefix}-${field}`} className="text-xs font-medium">
        {label}
      </label>
      <Input
        id={`${prefix}-${field}`}
        autoComplete="off"
        value={String(form[field] ?? "")}
        onChange={(event) => {
          const value = event.target.value;
          setForm((prev) => ({
            ...prev,
            [field]: field === "imap_port" || field === "smtp_port" ? Number(value) || 0 : value,
          }));
        }}
      />
    </div>
  );
  return (
    <div className="flex flex-col gap-3 border-t pt-3">
      <p className="text-xs text-muted-foreground">
        IMAP ve SMTP yalnızca TLS ile bağlanır; klasör salt okunur açılır. Parolaları kimlik
        bilgilerinde <code>channel_email</code> altında <code>imap_password</code> ve{" "}
        <code>smtp_password</code> adıyla sakla.
      </p>
      {account.email_auth_unverified ? (
        <Alert role="status">
          <AlertDescription>
            Son kabul edilen e-postada Authentication-Results başlığı yoktu: gönderen doğrulanamadı.
          </AlertDescription>
        </Alert>
      ) : null}
      <div className="grid gap-2 sm:grid-cols-2">
        {text("imap_host", "IMAP sunucusu")}
        {text("imap_port", "IMAP portu")}
        {text("username", "Kullanıcı adı")}
        {text("address", "Friday'nin adresi")}
        {text("folder", "Klasör")}
        {text("smtp_host", "SMTP sunucusu")}
        {text("smtp_port", "SMTP portu")}
        <div className="flex flex-col gap-1">
          <label htmlFor={`${prefix}-smtp_security`} className="text-xs font-medium">
            SMTP güvenliği
          </label>
          <select
            id={`${prefix}-smtp_security`}
            className={SELECT_CLASS}
            value={form.smtp_security}
            onChange={(event) =>
              setForm((prev) => ({ ...prev, smtp_security: event.target.value as SmtpSecurity }))
            }
          >
            <option value="ssl">SSL/TLS (465)</option>
            <option value="starttls">STARTTLS (587)</option>
          </select>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor={`${prefix}-idle`} className="text-xs font-medium">
            Anlık posta (IMAP IDLE)
          </label>
          <select
            id={`${prefix}-idle`}
            className={SELECT_CLASS}
            value={form.idle ?? "auto"}
            onChange={(event) =>
              setForm((prev) => ({ ...prev, idle: event.target.value as EmailIdle }))
            }
          >
            <option value="auto">Açık: sunucu destekliyorsa saniyeler içinde</option>
            <option value="off">Kapalı: 2 dakikada bir kontrol et</option>
          </select>
        </div>
      </div>
      <div>
        <Button variant="outline" disabled={busy} onClick={() => onSave(form)}>
          E-posta ayarlarını kaydet
        </Button>
      </div>
      <div className="flex flex-wrap items-end gap-2">
        <div className="flex flex-col gap-1">
          <label htmlFor={`${prefix}-pair-address`} className="text-sm font-medium">
            Eşleştirilecek adres
          </label>
          <Input
            id={`${prefix}-pair-address`}
            type="email"
            autoComplete="off"
            value={address}
            onChange={(event) => setAddress(event.target.value)}
          />
        </div>
        <Button
          disabled={busy || !address.includes("@")}
          onClick={() => {
            onStartPairing(address.trim());
            setAddress("");
          }}
        >
          E-posta eşleşmesi başlat
        </Button>
      </div>
    </div>
  );
}
