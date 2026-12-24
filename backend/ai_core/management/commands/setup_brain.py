"""Connect Friday's brain: rows, checks, the owner's consent, one small trial
(Phase 23 D4, D5, D7; ADR-023). `make friday-brain` runs it in `web`; runbook
docs/runbooks/friday-brain.md.

    manage.py setup_brain              # needs a terminal for consent and trial
    manage.py setup_brain --limit 20   # the monthly limit without the question
    manage.py setup_brain --check      # look at the no-retention list again

In this order, and every step may be the last one:

1. the monthly limit over every gateway call (`set_total_budget`);
2. the three brain rows, new ones switched off;
3. local rows whose server or model is gone, and other cloud rows, are listed;
4. OpenRouter's public no-retention list must name each model on an allowed
   upstream that keeps nothing; the key's own limit is shown;
5. the owner types `evet` in a terminal after reading what goes where;
6. one small fixed call per row through the gateway (`ops.preflight`, pinned).
   The row is switched on for it and off again unless it passes;
7. only then `personal_data_allowed`.

A row that already passed keeps working and is not tried again (`--new-key`
asks for it). Without a terminal nothing after step 4 happens. Every change is
audited; a run that is stopped anywhere can simply be repeated.

`--check` repeats step 4 and changes one thing: a brain row whose model the list
no longer supports loses `personal_data_allowed`. A list that cannot be read
changes nothing.

Exit code: 0 when all three rows are connected (`--check`: when nothing had to
be taken away), 3 when every listed row was tried and something is still missing
(the key needs no second round: friday_brain.py), 130 when interrupted, else 1.
"""

import io
import os
import re
import sys

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import transaction

from ai_core import brain, budgets, openrouter, pools
from ai_core.exceptions import (
    EMPTY_ANSWER,
    KEY_LIMIT,
    NO_CREDIT,
    NO_ROUTE,
    UPSTREAM_TROUBLE,
    GatewayError,
)
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelProvider, ModelTier

# ADR-003 keeps ai_core free of business-app imports; this operator command
# shares the `set_provider_personal_data` exception (pyproject.toml
# `ignore_imports`): every change must be audited and `record_audit` is the
# only sanctioned audit writer. No gateway/runtime code path imports it.
from audit.services import record_audit

PURPOSE = "ops.preflight"
TRIAL_MESSAGES = [
    {"role": "user", "content": "Bu bir bağlantı denemesi. Yalnızca şu kelimeyle yanıtla: merhaba"}
]
TRIAL_MAX_TOKENS = 32
OWNER_DECISION = "owner decision 2026-12-23"
YES = "evet"
# How the owner repeats a command, from the Mac's own terminal.
MANAGE = "docker exec -it friday-web-1 uv run python manage.py"
TRIED = 3  # known to deploy/host/friday_brain.py
INTERRUPTED = 130
_THOUSANDS = re.compile(r"[1-9]\d{0,2}(?:[.,]\d{3})+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")

CONSENT = """
Friday'in beyni bu Mac'te değil; soruların yanıtlanmak için internete gider.

Ne gider:
  - Friday'e yazdıkların ve o sohbetin geçmişi (özel işaretli sohbetlerde de);
    sesle söylediklerin yazıya çevrilmiş olarak
  - eski bir sohbeti sorduğunda, eski sohbetlerinden bulunan kısa parçalar
  - her sohbette, Hafıza'daki "Çekirdek bloklar": Friday'i, seni, odağını,
    projelerini ve tercihlerini anlatan metinler (özel işaretlediklerin gitmez)
  - onayladığın normal anılar ve bilgi tabanındaki normal belgeler
  - Friday'in senin için okuduğu kişisel bilgiler: takvim, posta, bağladığın
    diğer kaynaklar ve ileride ekrandaki yazılar
  - sohbete eklediğin dosyalardan yalnızca buluta izin verdiklerin
  - gece öğrenmesi için, açtığın kaynaklardan henüz onaylamadığın ham metinler:
    takvim, Git commit'leri, kod işleri (harness), Claude Code ve Codex
    oturumların, Obsidian gelen kutusu. Hangisinin açık olduğu Friday'deki
    "Öğrenme kaynakları" sayfasında yazar

Nereye gider:
  - yanıtlar için Anthropic'in Claude Haiku 5.5 ve Claude Sonnet 5.6 modellerine
  - anıları aramak için Amazon'un Titan modeline
  - bu modellerin çalıştığı Amazon (Bedrock) ve Google (Vertex) sunucularına;
    istekler oraya OpenRouter üzerinden geçer

Saklanır mı:
  - Her istek "saklama yok, eğitimde kullanma yok" koşuluyla gönderilir.
    Bu koşula uymak onların sözüdür; Friday bunu kendisi denetleyemez.

Ne asla gitmez:
  - özel işaretlediğin anılar, notlar ve belgeler
  - buluta izin vermediğin bir dosya ve o dosyanın konuşulduğu sohbet
    (başka bir sohbette yapılan aramada da çıkmaz)
  - ekran görüntüleri ve ses kayıtları
"""

LIST_PROBLEMS = {
    "not_listed": "saklama yapmayan sunucular listesinde yok",
    "safety_retention": "izinli bir sunucu bu model için veri saklayabiliyor",
}
CALL_PROBLEMS = {
    "auth_error": "OpenRouter anahtarı kabul etmedi",
    "budget_exceeded": "aylık sınır bu denemeye yetmiyor; sınırı artırıp yinele",
    "no_provider": "satır kullanılamıyor (anahtar ya da ayar eksik)",
    "rate_limit": "OpenRouter şu an çok yoğun; biraz sonra yinele",
    "timeout": "OpenRouter'a ulaşılamadı ya da yanıt gelmedi",
    "provider_error": "OpenRouter isteği yerine getirmedi; biraz sonra yinele",
    EMPTY_ANSWER: "model yanıt yazamadan sınıra takıldı; yinele",
    # The reasons OpenRouter documents, when it gave one.
    NO_CREDIT: (
        "OpenRouter hesabında bakiye yok ya da anahtara koyduğun sınır doldu; openrouter.ai'de "
        "bakiyene ve anahtarın sınırına bak, sonra yinele"
    ),
    KEY_LIMIT: (
        "anahtarın OpenRouter'daki kendi sınırı doldu; openrouter.ai/keys sayfasında sınırı "
        "yükselt, sonra yinele"
    ),
    NO_ROUTE: "şu an saklama yapmayan izinli bir sunucu yok; daha sonra yinele",
    UPSTREAM_TROUBLE: "modelin sunucusunda geçici bir sorun var; biraz sonra yinele",
}

# With `retryable`: a 429, a timeout or a 5xx. They say nothing about the row.
PASSING = {"rate_limit", "timeout", "provider_error"}
# Friday's own limit refused the trial before anything was sent.
LIMIT_SPENT = "budget_exceeded"


# Seams for the tests.
def is_terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask(prompt):
    """One typed line; the end of the input counts as an empty one."""
    try:
        return input(prompt)
    except EOFError:
        return ""


def client():
    return openrouter.OpenRouterClient()


def _usd(amount):
    """`10` -> "10 $", `1.5` -> "1,50 $", `0.0000123` -> "0,000012 $"."""
    if amount == amount.to_integral_value():
        text = f"{amount:.0f}"
    elif abs(amount) >= 1:
        text = f"{amount:.2f}"
    else:
        text = f"{amount:.6f}".rstrip("0").rstrip(".")
    return f"{text.replace('.', ',')} $"


def _plain(text, limit=60):
    """A model's words made safe for a terminal."""
    return " ".join(_CONTROL.sub(" ", str(text)).split())[:limit]


class _NotConnected(Exception):  # noqa: N818 -- an ending, not a crash
    code = 1


class _Tried(_NotConnected):
    code = TRIED


class Command(BaseCommand):
    help = "Connect Friday's brain (OpenRouter rows, checks, consent, trial)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", default="", help="Monthly limit in USD, e.g. 10 or 12.50")
        parser.add_argument(
            "--new-key", action="store_true", help="The key changed: try every row again."
        )
        parser.add_argument(
            "--check", action="store_true", help="Only read the no-retention list again."
        )

    def handle(self, *args, **options):
        self.terminal = is_terminal()
        try:
            if options["check"]:
                self.check()
            else:
                self.connect(limit=options["limit"], new_key=options["new_key"])
        except _NotConnected as ending:
            if str(ending):
                self.say(str(ending))
            sys.exit(ending.code)
        except KeyboardInterrupt:
            self.say("\nYarıda kesildi. Aynı komut kaldığı yerden sürdürür.")
            sys.exit(INTERRUPTED)

    def say(self, text=""):
        self.stdout.write(text)

    # --- the whole way

    def connect(self, *, limit, new_key):
        self.set_limit(limit)
        rows = self.store_rows()
        dead = brain.dead_local_rows()
        self.list_other_rows(dead)
        if not pools.slot_is_set(brain.KEY_ENV):
            raise _NotConnected(
                "OpenRouter anahtarı yok. Mac'te, Friday klasöründe `make friday-brain` yaz."
            )
        listed = self.read_list()
        self.show_key()

        for row in brain.ROWS:
            if row.name not in listed and rows[row.name].personal_data_allowed:
                self.take_personal_data(row, "no longer on the no-retention list")
        to_try = [
            row
            for row in brain.ROWS
            if row.name in listed and (new_key or not brain.is_connected(rows[row.name]))
        ]
        if to_try or dead:
            self.ask_consent(to_try, dead)
            self.switch_off(dead)
        passed = [self.try_row(row, brain.is_connected(rows[row.name])) for row in to_try]

        if len(listed) < len(brain.ROWS) or not all(passed):
            raise _Tried("Her şey tamam değil; bağlı olan satırlar çalışır.")
        self.say("Beyin bağlı: üç satır da denendi ve kişisel veriye izinli.")

    # --- 1. the limit

    def set_limit(self, typed):
        budget = AIBudget.objects.filter(name=budgets.TOTAL_BUDGET_NAME).first()
        current = budget.monthly_limit_usd if budget is not None else None
        if current is None:
            current = budgets.default_total_monthly_usd()
        amount = self.parse_limit(typed) if typed else None
        if typed and amount is None:
            raise _NotConnected(f"Sınır anlaşılamadı: {_plain(typed)}. Örnek: 10 ya da 12,50")
        if amount is None and self.terminal:
            self.say("Bir ayda en çok kaç dolar harcansın? Sınır dolunca ücretli çağrılar durur.")
            while amount is None:
                answer = ask(f"Aylık sınır [{_usd(current)}]: ").strip()
                amount = self.parse_limit(answer) if answer else current
                if amount is None:
                    self.say("Bunu anlayamadım. Binlik ayırmadan yaz; örnek: 10 ya da 12,50")
        if amount is None:
            amount = current
        call_command("set_total_budget", f"{amount:f}", stdout=io.StringIO())
        self.say(f"Aylık sınır: {_usd(amount)}")
        month = brain.month()
        if month is not None and month.spent > 0:
            self.say(f"Bu ay şimdiye kadar: {_usd(month.spent)}")

    @staticmethod
    def parse_limit(text):
        text = text.strip().lower().removesuffix("usd").removesuffix("dolar")
        text = text.strip().strip("$").strip()
        if _THOUSANDS.fullmatch(text):
            return None  # "1.000": one, or a thousand?
        return budgets.parse_usd(text.replace(",", "."))

    # --- 2. the rows

    def store_rows(self):
        rows = {}
        for spec in brain.ROWS:
            with transaction.atomic():
                row = ModelProvider.objects.select_for_update().filter(name=spec.name).first()
                created = row is None
                if created:
                    row = ModelProvider(name=spec.name, is_active=False)
                fields = spec.fields()
                changed = [name for name, value in fields.items() if getattr(row, name) != value]
                for name in changed:
                    setattr(row, name, fields[name])
                # Another model, host or key: what was tried is no longer this row.
                rerouted = not created and bool(set(changed) & set(brain.ROUTE_FIELDS))
                if rerouted:
                    row.is_active = row.personal_data_allowed = False
                    row.dimension = 0
                if changed:
                    row.save()
                tiers = set(row.tiers.values_list("tier", flat=True))
                retiered = tiers != set(spec.tiers)
                if retiered:
                    row.tiers.exclude(tier__in=spec.tiers).delete()
                    for tier in spec.tiers:
                        ModelTier.objects.get_or_create(tier=tier, provider=row)
                if changed or retiered:
                    record_audit(
                        action="ai_core.brain_row_set",
                        resource=row,
                        metadata={
                            "via": "management_command",
                            "provider": row.name,
                            "created": created,
                            "changed": [*changed, *(["tiers"] if retiered else [])],
                            "switched_off": rerouted,
                        },
                    )
            rows[spec.name] = row
        return rows

    # --- 3. the other rows

    def list_other_rows(self, dead):
        for provider, gap in dead:
            what = "sunucusu çalışmıyor" if gap == brain.NO_SERVER else "modeli silinmiş"
            self.say(f"Yanıt veremeyen yerel satır: {provider.name} ({what})")
        if any(gap == brain.NO_SERVER for _, gap in dead):
            self.say(
                "Çalışmayan sunucu yalnızca kapalı da olabilir. Onu kullanıyorsan önce aç, "
                "sonra bu komutu yinele."
            )
        others = [row.name for row in brain.other_cloud_rows()]
        if others:
            self.say(f"Açık olan başka bulut satırları (dokunulmadı): {', '.join(others)}")
        if getattr(settings, "AI_FAKE_PROVIDER", False):
            self.say(
                "Uyarı: deneme modu açık (AI_FAKE_PROVIDER); Friday bazı işlerde sahte yanıt "
                "verir. deploy/docker/.env içinde AI_FAKE_PROVIDER=false yap."
            )

    def switch_off(self, dead):
        for provider, _ in dead:
            flag = "allow" if provider.personal_data_allowed else "deny"
            self.set_provider(provider.name, reason="local server or model gone", deactivate=True)
            self.say(
                f"Kapatıldı: {provider.name}. Yeniden açmak için: "
                f"{MANAGE} set_provider_personal_data {provider.name} --{flag} --activate"
            )

    # --- 4. the lookups

    def read_list(self):
        """The names of the brain rows the public list supports."""
        try:
            endpoints = client().zdr_endpoints()
        except openrouter.OpenRouterError as error:
            record_audit(
                action="ai_core.brain_checked",
                metadata={"via": "management_command", "failed": error.code},
            )
            endpoints = None
        if endpoints is None:
            raise _NotConnected(
                "OpenRouter'ın saklama yapmayan sunucular listesi okunamadı; hiçbir izin "
                "değişmedi. İnternet bağlantına bak, sonra yinele."
            )
        gaps = {row.name: brain.zdr_gap(row, endpoints) for row in brain.ROWS}
        record_audit(
            action="ai_core.brain_checked",
            metadata={"via": "management_command", "gaps": gaps},
        )
        for row in brain.ROWS:
            gap = gaps[row.name]
            self.say(f"{row.title}: {LIST_PROBLEMS[gap] if gap else 'saklama yapmayan listede'}")
        return {name for name, gap in gaps.items() if not gap}

    def show_key(self):
        """Information only, except that a refused key ends the run here."""
        info = refused = None
        try:
            info = client().key_info(os.environ.get(brain.KEY_ENV, ""))
        except openrouter.OpenRouterError as error:
            refused = error.code == openrouter.REFUSED
        if refused:
            raise _NotConnected(
                "OpenRouter anahtarı kabul etmedi; hiçbir şey gönderilmedi. Yeni bir anahtarla "
                "yinele."
            )
        advice = "İkinci bir güvence olarak openrouter.ai'de anahtara ayda 10 $ sınır koyabilirsin."
        if info is None:
            self.say("Anahtarın kendi sınırı okunamadı.")
        elif info.limit is None:
            self.say(f"Anahtarın kendi sınırı yok. {advice}")
        else:
            period = {"daily": "günlük", "weekly": "haftalık", "monthly": "aylık"}.get(
                info.limit_reset, "toplam"
            )
            left = info.limit_remaining
            rest = f", kalan {_usd(left)}" if left is not None else ""
            self.say(f"Anahtarın OpenRouter'daki kendi sınırı: {_usd(info.limit)} ({period}{rest})")

    # --- 5. the consent

    def ask_consent(self, to_try, dead):
        if not self.terminal:
            raise _NotConnected(
                "Onay için bir Terminal penceresi gerekli; deneme yapılmadı, kişisel veri kapalı. "
                "Mac'te `make friday-brain` yaz."
            )
        if to_try:
            self.say(CONSENT)
            self.say("Onay verirsen önce küçük bir deneme yapılır: kişisel bir şey içermeyen")
            self.say("birkaç sabit cümle gönderilir; genellikle bir sentten az, en çok üç sent")
            self.say("tutar. Geçerse beyin açılır.")
        if dead:
            names = ", ".join(provider.name for provider, _ in dead)
            self.say(f"Yanıt veremeyen yerel satırlar kapatılır (silinmez): {names}")
        agreed = ask("Kabul ediyorsan evet yaz: ").strip().lower() == YES
        record_audit(
            action="ai_core.brain_consent",
            metadata={
                "via": "management_command",
                "agreed": agreed,
                "rows": [row.name for row in to_try],
                "switch_off": [provider.name for provider, _ in dead],
            },
        )
        if not agreed:
            now = ModelProvider.objects.filter(name__in=brain.NAMES)
            connected = any(brain.is_connected(row) for row in now)
            still = " Daha önce bağlanan satırlar bağlı kalır." if connected else ""
            raise _NotConnected(f"Onay verilmedi; hiçbir şey gönderilmedi ve açılmadı.{still}")

    # --- 6. and 7. the trial, then personal data

    def try_row(self, row, was_connected):
        """One call on `row`. It is active, without personal data, only while
        the call runs; whatever ends the call early switches it off again. Only a
        row that had passed before and now met a passing trouble, or this month's
        spent limit, stays on."""
        problem, self.passing_trouble = "interrupted", False
        self.set_provider(row.name, allow=False, activate=True, reason="trial")
        try:
            problem = self.trial(row)
        finally:
            keep = was_connected and self.passing_trouble
            if problem and not keep:
                self.set_provider(row.name, allow=False, deactivate=True, reason="trial failed")
        if problem and keep:
            self.set_provider(row.name, allow=True, reason="passed before; passing trouble")
            self.say(f"{row.title}: deneme olmadı ama satır bağlı kaldı. Neden: {problem}")
            return False
        if problem:
            self.say(f"{row.title}: olmadı, satır kapalı kaldı. Neden: {problem}")
            return False
        self.set_provider(row.name, allow=True, reason=OWNER_DECISION)
        return True

    def trial(self, row):
        """ "" when the row passed, else what went wrong in the owner's words."""
        gateway = InferenceGateway()
        width = None
        try:
            if row.capability == brain.EMBEDDING:
                result = gateway.embed(PURPOSE, list(brain.TRIAL_SENTENCES), only_provider=row.name)
            else:
                result = gateway.complete(
                    PURPOSE,
                    TRIAL_MESSAGES,
                    params={"max_tokens": TRIAL_MAX_TOKENS},
                    only_provider=row.name,
                )
        except GatewayError as error:
            code = error.reason or error.error_type
            problem = CALL_PROBLEMS.get(code, f"beklenmeyen hata ({code})")
            self.passing_trouble = error.error_type == LIMIT_SPENT or (
                error.retryable and error.error_type in PASSING
            )
            self.audit_trial(row, passed=False, problem=code)
            return problem

        problem = ""
        if row.capability == brain.EMBEDDING:
            width = brain.embedding_width(result.vectors)
            if not width:
                problem = "yanıt kullanılabilir vektörler değil"
            elif not brain.understands_turkish(result.vectors):
                problem = "benzer iki Türkçe cümleyi ayırt edemedi"
            answer = f"{width} sayılık vektörler"
        else:
            answer = _plain(result.text)
            if not answer:
                problem = "boş yanıt geldi"
        upstream = (result.usage.context_report or {}).get("upstream", "")
        if not brain.upstream_allowed(row, upstream):
            problem = f"yanıt izinli olmayan bir sunucudan geldi: {upstream}"
        where = upstream or "adı bildirilmedi (istek yalnızca izinli sunuculara açıktı)"
        self.say(
            f"{row.title}: {answer or '-'} | sunucu: {where} | "
            f"maliyet: {_usd(result.usage.estimated_cost)}"
        )
        self.audit_trial(
            row, passed=not problem, problem=problem, upstream=upstream, dimension=width
        )
        return problem

    def audit_trial(self, row, *, passed, problem="", upstream="", dimension=None):
        with transaction.atomic():
            provider = ModelProvider.objects.select_for_update().get(name=row.name)
            if passed and dimension:
                provider.dimension = dimension
                provider.save(update_fields=["dimension", "updated_at"])
            record_audit(
                action="ai_core.brain_trial",
                resource=provider,
                metadata={
                    "via": "management_command",
                    "provider": row.name,
                    "passed": passed,
                    "problem": problem,
                    "upstream": upstream,
                    **({"dimension": dimension} if dimension else {}),
                },
            )

    @staticmethod
    def set_provider(name, *, allow=None, activate=False, deactivate=False, reason):
        """The one audited way these flags change (`allow=None`: as it is)."""
        if allow is None:
            allow = ModelProvider.objects.get(name=name).personal_data_allowed
        flags = ["--allow" if allow else "--deny", "--reason", reason]
        if activate or deactivate:
            flags.append("--activate" if activate else "--deactivate")
        call_command("set_provider_personal_data", name, *flags, stdout=io.StringIO())

    def take_personal_data(self, row, reason):
        self.set_provider(row.name, allow=False, reason=reason)
        self.say(f"{row.title}: kişisel veri izni kaldırıldı.")

    # --- --check

    def check(self):
        listed = self.read_list()
        lost = [
            row
            for row in brain.ROWS
            if row.name not in listed
            and ModelProvider.objects.filter(name=row.name, personal_data_allowed=True).exists()
        ]
        for row in lost:
            self.take_personal_data(row, "no longer on the no-retention list")
        if len(listed) < len(brain.ROWS):
            raise _NotConnected("")
        self.say("Listede bir değişiklik yok; hiçbir şey değiştirilmedi.")
