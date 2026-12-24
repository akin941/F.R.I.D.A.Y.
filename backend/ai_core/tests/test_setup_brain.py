"""Phase 23 D4, D5, D7, D9: `manage.py setup_brain` and `ai_core.brain`.

The real adapter runs over an `httpx.MockTransport`, the lookups over a fake
client: no network, no key, no model."""

import io
import json
import socketserver
import ssl
import threading
import time
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
from django.apps import apps
from django.core.management import call_command

from ai_core import brain
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.management.commands import setup_brain
from ai_core.models import AIBudget, ModelProvider, ModelTier, ModelUsage
from ai_core.openrouter import KeyInfo, OpenRouterError, ZdrEndpoint
from ai_core.profiles import profile_of
from audit.models import AuditLog

pytestmark = pytest.mark.django_db

KEY = "sk-or-v1-placeholder-not-a-key"
GOOD_VECTORS = [[1.0, 0.1, 0.0, 0.0], [1.0, 0.2, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]
GOOD_LIST = [
    ZdrEndpoint(row.model_id, tag, False)
    for row in brain.ROWS
    for tag in ("amazon-bedrock", "google-vertex/global")
    if tag.partition("/")[0] in row.upstreams
]


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = False
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_BUDGET_TOTAL_MONTHLY_USD = ""
    monkeypatch.setenv(brain.KEY_ENV, KEY)


class Vendor:
    """OpenRouter as the command sees it: both lookups and the model calls."""

    def __init__(self):
        self.endpoints = GOOD_LIST
        self.key = KeyInfo(limit=Decimal("10"), limit_reset="monthly")
        self.calls = []  # (model, body)
        self.upstream = "Amazon Bedrock"
        self.vectors = GOOD_VECTORS
        self.text = "merhaba"
        self.finish = "stop"
        self.broken = {}  # model id -> (status, body) or an exception
        self.seen = []  # (row name, active, personal) while a call runs

    def zdr_endpoints(self):
        if isinstance(self.endpoints, Exception):
            raise self.endpoints
        return self.endpoints

    def key_info(self, api_key):
        assert api_key == KEY
        if isinstance(self.key, Exception):
            raise self.key
        return self.key

    def __call__(self, request):
        body = json.loads(request.content)
        self.calls.append((body["model"], body))
        row = ModelProvider.objects.get(model_id=body["model"])
        self.seen.append((row.name, row.is_active, row.personal_data_allowed))
        failure = self.broken.get(body["model"])
        if isinstance(failure, BaseException):
            raise failure
        if failure:
            return httpx.Response(failure[0], json=failure[1])
        extra = {"provider": self.upstream} if self.upstream else {}
        if request.url.path.endswith("/embeddings"):
            data = [
                {"object": "embedding", "index": i, "embedding": vector}
                for i, vector in enumerate(self.vectors)
            ]
            usage = {"prompt_tokens": 40, "total_tokens": 40, "cost": 0.0000008}
            answer = {"object": "list", "model": "m", "data": data, "usage": usage}
        else:
            message = {"role": "assistant", "content": self.text}
            answer = {
                "id": "gen-1",
                "object": "chat.completion",
                "created": 1,
                "model": "m",
                "choices": [{"index": 0, "finish_reason": self.finish, "message": message}],
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 3,
                    "total_tokens": 23,
                    "cost": 0.0000035,
                },
            }
        return httpx.Response(200, json={**answer, **extra})


@pytest.fixture
def vendor(monkeypatch):
    vendor = Vendor()
    monkeypatch.setattr(setup_brain, "client", lambda: vendor)
    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(vendor))
    monkeypatch.setattr(brain, "probe_transport", httpx.MockTransport(no_server))
    return vendor


def no_server(request):
    raise httpx.ConnectError("refused")


class Owner:
    """What is typed in the terminal; every question is recorded."""

    def __init__(self, monkeypatch):
        self.terminal = True
        self.answers = {"Aylık": "", "Kabul": "evet"}
        self.asked = []
        monkeypatch.setattr(setup_brain, "is_terminal", lambda: self.terminal)
        monkeypatch.setattr(setup_brain, "ask", self.ask)

    def ask(self, prompt):
        self.asked.append(prompt)
        answer = next(value for start, value in self.answers.items() if prompt.startswith(start))
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def owner(monkeypatch):
    return Owner(monkeypatch)


def run(*args):
    """`(exit code, output)`."""
    out = io.StringIO()
    code = 0
    try:
        call_command("setup_brain", *args, stdout=out)
    except SystemExit as stop:
        code = stop.code
    return code, out.getvalue()


def rows():
    return {row.name: row for row in ModelProvider.objects.filter(name__in=brain.NAMES)}


def flags():
    return {name: (row.is_active, row.personal_data_allowed) for name, row in rows().items()}


ON = dict.fromkeys(brain.NAMES, (True, True))
OFF = dict.fromkeys(brain.NAMES, (False, False))


def actions():
    return list(AuditLog.objects.order_by("created_at", "id").values_list("action", flat=True))


def local_row(name="ollama-local", **fields):
    defaults = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "model_id": "llama3.1:8b",
        "base_url": "http://host.docker.internal:11434/v1",
        "api_key_env_var": "OLLAMA_API_KEY",
        "locality": "local",
        "priority": 5,
        "personal_data_allowed": True,
    }
    return ModelProvider.objects.create(name=name, **{**defaults, **fields})


# --- the whole way


def test_the_whole_way(vendor, owner):
    code, text = run()
    assert code == 0
    assert flags() == ON
    stored = rows()
    daily, strong, memory = (stored[row.name] for row in brain.ROWS)
    assert (daily.model_id, daily.priority) == ("anthropic/claude-haiku-5.5", 2)
    assert (strong.model_id, strong.priority) == ("anthropic/claude-sonnet-5.6", 3)
    assert (daily.input_price_per_mtok, daily.output_price_per_mtok) == (
        Decimal("0.10"),
        Decimal("0.50"),
    )
    assert (daily.ceiling_input_price_per_mtok, daily.ceiling_output_price_per_mtok) == (
        Decimal("0.50"),
        Decimal("2.50"),
    )
    assert daily.max_output_tokens == strong.max_output_tokens == 4096
    assert daily.upstream_providers == ["amazon-bedrock", "google-vertex"]
    assert memory.upstream_providers == ["amazon-bedrock"]
    assert (memory.capability, memory.dimension) == ("embedding", 4)
    tiers = set(ModelTier.objects.values_list("provider__name", "tier"))
    assert tiers == {("brain-daily", "cheap"), ("brain-daily", "mid"), ("brain-strong", "strong")}
    total = AIBudget.objects.get(name="total_monthly")
    assert (total.monthly_limit_usd, total.is_active) == (Decimal("10"), True)

    assert "Aylık sınır: 10 $" in text
    assert "merhaba | sunucu: Amazon Bedrock | maliyet: 0,000004 $" in text
    assert text.rstrip().endswith("Beyin bağlı: üç satır da denendi ve kişisel veriye izinli.")
    assert KEY not in text


def test_the_trial_is_small_fixed_and_without_personal_data(vendor, owner):
    run()
    # Active for its own trial, never with personal data allowed.
    assert vendor.seen == [(row.name, True, False) for row in brain.ROWS]
    (_, daily), _, (_, memory) = vendor.calls
    assert daily["max_tokens"] == 32
    assert "temperature" not in daily
    assert daily["provider"] == {
        "zdr": True,
        "data_collection": "deny",
        "only": ["amazon-bedrock", "google-vertex"],
    }
    assert memory["input"] == list(brain.TRIAL_SENTENCES)
    usage = ModelUsage.objects.all()
    assert {(row.purpose, row.success) for row in usage} == {("ops.preflight", True)}
    assert len(usage) == 3


def test_the_order_is_check_then_consent_then_trial_then_permission(vendor, owner):
    run()
    seen = actions()
    order = [
        seen.index("ai_core.total_budget_set"),
        seen.index("ai_core.brain_row_set"),
        seen.index("ai_core.brain_checked"),
        seen.index("ai_core.brain_consent"),
        seen.index("ai_core.brain_trial"),
    ]
    assert order == sorted(order)
    allowed = AuditLog.objects.filter(
        action="ai_core.provider_personal_data_set", metadata__personal_data_allowed=True
    )
    assert allowed.count() == 3
    assert {row.metadata["reason"] for row in allowed} == {"owner decision 2026-12-23"}
    for row in allowed:
        trial = AuditLog.objects.get(
            action="ai_core.brain_trial", metadata__provider=row.metadata["provider"]
        )
        assert trial.metadata["passed"] and trial.created_at < row.created_at


def test_a_second_run_asks_nothing_sends_nothing_and_changes_nothing(vendor, owner):
    run()
    before = list(ModelProvider.objects.order_by("name").values())
    vendor.calls.clear()
    owner.asked.clear()
    code, _ = run()
    assert code == 0
    assert vendor.calls == []
    assert [prompt for prompt in owner.asked if prompt.startswith("Kabul")] == []
    assert list(ModelProvider.objects.order_by("name").values()) == before


def test_a_new_key_tries_every_row_again(vendor, owner):
    run()
    vendor.calls.clear()
    code, _ = run("--new-key")
    assert code == 0 and len(vendor.calls) == 3
    assert flags() == ON
    vendor.broken = {brain.DAILY.model_id: (401, {"error": {"message": KEY}})}
    code, text = run("--new-key")
    assert code == setup_brain.TRIED == 3
    assert flags() == {**ON, "brain-daily": (False, False)}
    assert "OpenRouter anahtarı kabul etmedi" in text
    assert KEY not in text


@pytest.mark.parametrize("trouble", [429, 500, 502, 503, httpx.ReadTimeout("slow")])
def test_a_passing_trouble_keeps_a_row_that_worked(vendor, owner, trouble):
    broken = trouble if isinstance(trouble, Exception) else (trouble, {"error": {}})
    vendor.broken = {brain.DAILY.model_id: broken}
    assert run()[0] == setup_brain.TRIED
    assert flags() == {**ON, "brain-daily": (False, False)}  # it never passed
    vendor.broken = {}
    run()
    vendor.broken = {brain.DAILY.model_id: broken}
    code, text = run("--new-key")
    assert code == setup_brain.TRIED and flags() == ON
    assert "deneme olmadı ama satır bağlı kaldı" in text


def test_a_spent_limit_keeps_the_rows_that_worked(vendor, owner):
    run()
    ModelUsage.objects.create(purpose="chat", estimated_cost=Decimal("10"))
    ModelProvider.objects.filter(name="brain-strong").update(is_active=False)
    vendor.calls.clear()
    code, text = run("--new-key")
    assert code == setup_brain.TRIED
    assert vendor.calls == []  # refused here, before anything was sent
    assert flags() == {**ON, "brain-strong": (False, False)}  # it was not connected
    assert text.count("deneme olmadı ama satır bağlı kaldı") == 2
    assert "aylık sınır bu denemeye yetmiyor" in text


@pytest.mark.parametrize("status", [401, 402, 403])
def test_a_lasting_refusal_switches_a_row_off_that_worked(vendor, owner, status):
    run()
    vendor.broken = {brain.DAILY.model_id: (status, {"error": {}})}
    assert run("--new-key")[0] == setup_brain.TRIED
    assert flags() == {**ON, "brain-daily": (False, False)}


def test_a_refusal_after_the_permissions_were_withdrawn_promises_nothing(vendor, owner):
    run()
    ModelProvider.objects.filter(name="brain-embedding").update(is_active=False)
    vendor.endpoints = [e for e in GOOD_LIST if e.model_id == brain.MEMORY.model_id]
    owner.answers["Kabul"] = "hayır"
    code, text = run()
    assert code == 1 and text.count("kişisel veri izni kaldırıldı") == 2
    assert "Onay verilmedi" in text and "bağlı kalır" not in text


# --- the consent


def test_the_consent_says_what_goes_where_and_what_never_goes(vendor, owner):
    _, text = run()
    for words in (
        "Claude Haiku 5.5",
        "Claude Sonnet 5.6",
        "Titan",
        "Amazon (Bedrock)",
        "Google (Vertex)",
        "OpenRouter",
        "onların sözüdür",
        "takvim, posta",
        "özel işaretlediğin anılar",
        "ekran görüntüleri ve ses kayıtları",
        "sesle söylediklerin yazıya çevrilmiş olarak",
        "henüz onaylamadığın ham metinler",
        "eski sohbetlerinden bulunan kısa parçalar",
        'her sohbette, Hafıza\'daki "Çekirdek bloklar"',
        "metinler (özel işaretlediklerin gitmez)",
        "başka bir sohbette yapılan aramada da çıkmaz",
        "buluta izin vermediğin bir dosya ve o dosyanın konuşulduğu sohbet",
    ):
        assert words in text


def test_the_consent_names_every_source_the_night_learns_from():
    names = {
        "git": "Git commit'leri",
        "harness": "kod işleri (harness)",
        "claude_code_hooks": "Claude Code",
        "calendar": "takvim",
        "obsidian_inbox": "Obsidian gelen kutusu",
        "claude_code_transcripts": "Claude Code",
        "codex_transcripts": "Codex",
    }
    source = apps.get_model("memory", "IngestionSource")
    assert set(names) == set(source.Kind.values)
    text = setup_brain.CONSENT.partition("gece öğrenmesi")[2].partition("Nereye gider")[0]
    assert all(name in " ".join(text.split()) for name in names.values())


def test_the_promised_price_of_the_trial_is_its_most():
    """What every call may cost at most: a long prompt and the whole limit."""
    dollars = Decimal(0)
    for row in brain.ROWS[:2]:
        provider = ModelProvider(name=row.name, **row.fields())
        limit = profile_of(provider).output_cap(setup_brain.TRIAL_MAX_TOKENS)
        dollars += (row.ceiling[0] * 200 + row.ceiling[1] * limit) / 1_000_000
    dollars += brain.MEMORY.ceiling[0] * 200 / 1_000_000
    assert Decimal("0.01") < dollars < Decimal("0.03")


@pytest.mark.parametrize("answer", ["", "hayır", "e", "yes", "evett"])
def test_anything_but_evet_sends_nothing_and_switches_nothing(vendor, owner, answer):
    dead = local_row()
    owner.answers["Kabul"] = answer
    code, text = run()
    assert code == 1
    assert vendor.calls == []
    assert flags() == OFF
    dead.refresh_from_db()
    assert dead.is_active
    consent = AuditLog.objects.get(action="ai_core.brain_consent")
    assert consent.metadata["agreed"] is False
    assert "hiçbir şey gönderilmedi" in text


def test_without_a_terminal_there_is_no_trial_and_no_personal_data(vendor, owner):
    owner.terminal = False
    owner.answers = {}
    code, text = run()
    assert code == 1
    assert owner.asked == [] and vendor.calls == []
    assert flags() == OFF
    assert AIBudget.objects.get(name="total_monthly").monthly_limit_usd == 10
    assert "make friday-brain" in text


def test_the_real_terminal_check_and_question(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("evet\n"))
    assert setup_brain.is_terminal() is False  # a pipe is not the owner
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert setup_brain.ask("? ") == ""


# --- the limit


@pytest.mark.parametrize(
    ("typed", "stored"), [("20", "20"), ("12,50", "12.5"), ("5 $", "5"), ("1000", "1000")]
)
def test_the_limit_is_typed(vendor, owner, typed, stored):
    owner.answers["Aylık"] = ["çok", typed]
    code, text = run()
    assert code == 0
    assert AIBudget.objects.get(name="total_monthly").monthly_limit_usd == Decimal(stored)
    assert "Bunu anlayamadım" in text


@pytest.mark.parametrize("typed", ["1.000", "1,000", "12.500", "1.000.000", "2.000 dolar"])
def test_a_limit_that_could_be_a_thousand_is_asked_again(vendor, owner, typed):
    owner.answers["Aylık"] = [typed, "15"]
    _, text = run()
    assert "Binlik ayırmadan yaz" in text
    assert AIBudget.objects.get(name="total_monthly").monthly_limit_usd == 15


def test_a_refused_consent_says_what_stays_connected(vendor, owner):
    run()
    owner.answers["Kabul"] = "hayır"
    code, text = run("--new-key")
    assert code == 1 and flags() == ON
    assert "Daha önce bağlanan satırlar bağlı kalır." in text


def test_a_switched_off_row_loses_its_permission_too(vendor, owner):
    run()
    ModelProvider.objects.filter(name="brain-daily").update(is_active=False)
    vendor.endpoints = [e for e in GOOD_LIST if e.model_id != brain.DAILY.model_id]
    run()
    assert flags()["brain-daily"] == (False, False)


def test_enter_keeps_the_current_limit_and_the_option_replaces_the_question(vendor, owner):
    assert run("--limit", "25")[0] == 0
    assert [prompt for prompt in owner.asked if prompt.startswith("Aylık")] == []
    run()
    assert owner.asked[-1] == "Aylık sınır [25 $]: "
    assert AIBudget.objects.get(name="total_monthly").monthly_limit_usd == 25


def test_an_unreadable_limit_option_changes_nothing(vendor, owner):
    code, text = run("--limit", "-3")
    assert code == 1 and "Sınır anlaşılamadı" in text
    assert not rows()


def test_a_limit_too_small_for_the_trial_leaves_the_row_off(vendor, owner):
    code, text = run("--limit", "0")
    assert code == setup_brain.TRIED
    assert vendor.calls == [] and flags() == OFF
    assert "aylık sınır bu denemeye yetmiyor" in text


# --- the lookups


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda e: None, "listesinde yok"),
        (lambda e: ZdrEndpoint(e.model_id, e.tag, True), "veri saklayabiliyor"),
        (lambda e: ZdrEndpoint(e.model_id, e.tag, None), "veri saklayabiliyor"),
        (lambda e: ZdrEndpoint(e.model_id, "openai", False), "listesinde yok"),
    ],
)
def test_a_model_the_list_does_not_support_is_never_tried(vendor, owner, change, message):
    vendor.endpoints = [
        new
        for new in (change(e) if e.model_id == brain.STRONG.model_id else e for e in GOOD_LIST)
        if new
    ]
    code, text = run()
    assert code == setup_brain.TRIED
    assert flags() == {**ON, "brain-strong": (False, False)}
    assert brain.STRONG.model_id not in [model for model, _ in vendor.calls]
    assert message in text


def test_one_allowed_upstream_that_retains_is_enough_to_refuse():
    endpoints = [
        ZdrEndpoint(brain.DAILY.model_id, "amazon-bedrock", False),
        ZdrEndpoint(brain.DAILY.model_id, "google-vertex/eu", True),
    ]
    assert brain.zdr_gap(brain.DAILY, endpoints) == "safety_retention"
    # An upstream the row does not allow is never reached: it does not count.
    others = [endpoints[0], ZdrEndpoint(brain.DAILY.model_id, "somewhere", True)]
    assert brain.zdr_gap(brain.DAILY, others) == ""


def test_an_unreadable_list_changes_nothing(vendor, owner):
    run()
    before = flags()
    vendor.calls.clear()
    vendor.endpoints = OpenRouterError("unreachable")
    for args in ((), ("--new-key",), ("--check",)):
        code, text = run(*args)
        assert code == 1 and "okunamadı" in text
        assert flags() == before == ON
    assert vendor.calls == []


def test_a_refused_key_ends_the_run_before_the_consent(vendor, owner):
    vendor.key = OpenRouterError("refused")
    code, text = run()
    assert code == 1
    assert vendor.calls == [] and flags() == OFF
    assert "OpenRouter anahtarı kabul etmedi" in text
    assert not AuditLog.objects.filter(action="ai_core.brain_consent").exists()


@pytest.mark.parametrize(
    ("info", "words"),
    [
        (KeyInfo(), "Anahtarın kendi sınırı yok. İkinci bir güvence"),
        (
            KeyInfo(Decimal("10"), "monthly", Decimal("8.76")),
            "sınırı: 10 $ (aylık, kalan 8,76 $)",
        ),
        (OpenRouterError("unreachable"), "Anahtarın kendi sınırı okunamadı."),
    ],
)
def test_the_keys_own_limit_is_information_only(vendor, owner, info, words):
    vendor.key = info
    code, text = run()
    assert code == 0 and words in text


def test_no_key_ends_before_any_lookup(vendor, owner, monkeypatch):
    monkeypatch.delenv(brain.KEY_ENV)
    vendor.endpoints = AssertionError("must not be read")
    code, text = run()
    assert code == 1 and "make friday-brain" in text
    assert flags() == OFF


# --- the trial


@pytest.mark.parametrize(
    ("change", "row", "problem"),
    [
        ({"upstream": "Somewhere Else"}, None, "izinli olmayan bir sunucudan"),
        ({"upstream": "Google AI Studio"}, None, "izinli olmayan bir sunucudan"),
        ({"text": "  "}, "chat", "boş yanıt"),
        ({"vectors": [GOOD_VECTORS[0], GOOD_VECTORS[2], GOOD_VECTORS[1]]}, "memory", "ayırt"),
        ({"vectors": GOOD_VECTORS[:2]}, "memory", "kullanılabilir vektörler değil"),
        ({"vectors": [[1.0, 0.0], [1.0], [0.0]]}, "memory", "kullanılabilir vektörler değil"),
        ({"vectors": [[0.0, 0.0]] * 3}, "memory", "kullanılabilir vektörler değil"),
    ],
)
def test_a_failed_trial_leaves_the_row_off(vendor, owner, change, row, problem):
    for name, value in change.items():
        setattr(vendor, name, value)
    code, text = run()
    assert code == setup_brain.TRIED and problem in text
    failed = {
        None: brain.NAMES,
        "chat": ("brain-daily", "brain-strong"),
        "memory": ("brain-embedding",),
    }[row]
    assert flags() == {**ON, **dict.fromkeys(failed, (False, False))}
    if "brain-embedding" in failed:
        assert rows()["brain-embedding"].dimension == 0


@pytest.mark.parametrize("reported", ["", "Google", "amazon-bedrock", "google-vertex/global"])
def test_an_allowed_or_missing_upstream_name_passes(reported):
    assert brain.upstream_allowed(brain.DAILY, reported)


def test_a_missing_upstream_name_is_no_dead_end(vendor, owner):
    vendor.upstream = ""
    code, text = run()
    assert code == 0 and flags() == ON
    assert text.count("adı bildirilmedi (istek yalnızca izinli sunuculara açıktı)") == 3
    for _, body in vendor.calls:  # what the pass rests on
        sent = body["provider"]
        assert sent["zdr"] is True and sent["data_collection"] == "deny" and sent["only"]


def test_google_is_not_allowed_for_the_memory_row():
    assert not brain.upstream_allowed(brain.MEMORY, "Google")


@pytest.mark.parametrize(
    ("status", "error", "words"),
    [
        (402, {}, "bakiye yok"),
        (
            403,
            {"code": 403, "metadata": {"limit_source": "openrouter_key_limit"}},
            "kendi sınırı doldu",
        ),
        (403, {}, "isteği yerine getirmedi"),
        (
            503,
            {"message": "no available model provider that meets your routing requirements"},
            "saklama yapmayan izinli bir sunucu yok",
        ),
        (502, {}, "geçici bir sorun"),
        (529, {}, "geçici bir sorun"),
        (200, {"code": 402}, "bakiye yok ya da anahtara koyduğun sınır doldu"),
        (200, {"code": 502}, "geçici bir sorun"),
    ],
)
def test_a_vendor_failure_is_said_in_plain_words(vendor, owner, status, error, words):
    body = {"error": {"message": "raw vendor words", **error}}
    vendor.broken = {brain.DAILY.model_id: (status, body), brain.MEMORY.model_id: (status, body)}
    code, text = run()
    assert code == setup_brain.TRIED
    assert "raw vendor" not in text and "routing requirements" not in text
    assert text.count(words) == 2
    assert flags() == {
        "brain-daily": (False, False),
        "brain-strong": (True, True),
        "brain-embedding": (False, False),
    }


def test_an_answer_that_was_only_thinking_fails_with_its_own_words(vendor, owner):
    vendor.text, vendor.finish = "", "length"
    code, text = run()
    assert code == setup_brain.TRIED and "yanıt yazamadan sınıra takıldı" in text
    assert flags() == {**OFF, "brain-embedding": (True, True)}


def test_a_models_words_cannot_steer_the_terminal(vendor, owner):
    vendor.text = "\x1b[2Jmer\nhaba" + "x" * 500
    _, text = run()
    assert "\x1b" not in text
    assert "[2Jmer haba" in text and "x" * 60 not in text


@pytest.mark.parametrize("moment", ["limit", "consent", "trial"])
def test_ctrl_c_anywhere_leaves_nothing_half_open(vendor, owner, moment, monkeypatch):
    if moment == "limit":
        owner.answers["Aylık"] = KeyboardInterrupt()
    elif moment == "consent":
        owner.answers["Kabul"] = KeyboardInterrupt()
    else:
        original = setup_brain.InferenceGateway.complete

        def interrupted(self, purpose, messages, **kwargs):
            if kwargs["only_provider"] == "brain-strong":
                raise KeyboardInterrupt
            return original(self, purpose, messages, **kwargs)

        monkeypatch.setattr(setup_brain.InferenceGateway, "complete", interrupted)
    code, text = run()
    assert code == 130 and "Yarıda kesildi" in text
    expected = {
        "limit": {},
        "consent": OFF,
        "trial": {**OFF, "brain-daily": (True, True)},
    }[moment]
    assert flags() == expected


def test_a_run_after_an_interrupted_one_only_tries_what_is_missing(vendor, owner):
    vendor.broken = {brain.STRONG.model_id: (500, {"error": {}})}
    assert run()[0] == setup_brain.TRIED
    vendor.broken = {}
    vendor.calls.clear()
    assert run()[0] == 0
    assert [model for model, _ in vendor.calls] == [brain.STRONG.model_id]
    assert flags() == ON


# --- the rows


def test_a_changed_model_or_host_must_be_tried_again(vendor, owner):
    run()
    ModelProvider.objects.filter(name="brain-daily").update(base_url="https://example.test/v1")
    owner.answers["Kabul"] = "hayır"
    assert run()[0] == 1
    assert flags()["brain-daily"] == (False, False)
    assert rows()["brain-daily"].base_url == brain.BASE_URL
    assert flags()["brain-strong"] == (True, True)


def test_a_changed_price_or_tier_is_only_corrected(vendor, owner):
    run()
    ModelProvider.objects.filter(name="brain-daily").update(input_price_per_mtok=9, priority=50)
    ModelTier.objects.filter(provider__name="brain-daily", tier="mid").delete()
    ModelTier.objects.create(provider=rows()["brain-daily"], tier="strong")
    vendor.calls.clear()
    assert run()[0] == 0
    row = rows()["brain-daily"]
    assert (row.input_price_per_mtok, row.priority) == (Decimal("0.10"), 2)
    assert set(row.tiers.values_list("tier", flat=True)) == {"cheap", "mid"}
    assert vendor.calls == [] and flags() == ON


# --- dead local rows (D5)


def test_dead_local_rows_are_switched_off_with_the_same_yes(vendor, owner):
    chat, embedding = local_row(), local_row("ollama-embedding", capability="embedding")
    code, text = run()
    assert code == 0
    for row in (chat, embedding):
        row.refresh_from_db()
        assert (row.is_active, row.personal_data_allowed) == (False, True)
    assert "Yanıt veremeyen yerel satır: ollama-local (sunucusu çalışmıyor)" in text
    assert "kapalı da olabilir. Onu kullanıyorsan önce aç" in text
    assert (
        "docker exec -it friday-web-1 uv run python manage.py "
        "set_provider_personal_data ollama-local --allow --activate"
    ) in text
    assert len([prompt for prompt in owner.asked if prompt.startswith("Kabul")]) == 1


def models(*names, **extra):
    return lambda request: httpx.Response(200, json={"data": [{"id": n} for n in names], **extra})


def untrusted_certificate(request):
    raise httpx.ConnectError("tls") from ssl.SSLCertVerificationError("self-signed")


def raises(error):
    def handler(request):
        raise error

    return handler


@pytest.mark.parametrize(
    ("server", "gap"),
    [
        (no_server, "server"),
        (raises(httpx.ConnectTimeout("t")), "server"),
        (models("other"), "model"),
        (lambda r: httpx.Response(200, json={"object": "list", "data": None}), "model"),
        (models("llama3.1:8b"), ""),
        (raises(httpx.ReadTimeout("busy")), ""),
        (untrusted_certificate, ""),
        (lambda r: httpx.Response(500), ""),
        (lambda r: httpx.Response(200, text="hello"), ""),
        (lambda r: httpx.Response(200, json={"error": "x"}), ""),
    ],
)
def test_only_a_clear_answer_makes_a_local_row_dead(monkeypatch, server, gap):
    sent = []

    def handler(request):
        sent.append(request)
        return server(request)

    monkeypatch.setattr(brain, "probe_transport", httpx.MockTransport(handler))
    monkeypatch.setenv("OLLAMA_API_KEY", "placeholder")
    assert brain.local_row_gap(local_row()) == gap
    assert sent[0].url.path == "/v1/models"
    assert "authorization" not in sent[0].headers


def test_the_strict_question_sends_the_rows_key(monkeypatch):
    sent = []

    def handler(request):
        sent.append(request.headers.get("authorization"))
        return models("llama3.1:8b")(request)

    monkeypatch.setattr(brain, "probe_transport", httpx.MockTransport(handler))
    monkeypatch.setenv("OLLAMA_API_KEY", "placeholder")
    row = local_row()
    assert brain.local_row_answer(row, seconds=2) == brain.LISTED
    monkeypatch.delenv("OLLAMA_API_KEY")
    assert brain.local_row_answer(row, seconds=2) == brain.LISTED
    assert sent == ["Bearer placeholder", None]


@pytest.mark.parametrize(
    "fields",
    [
        {"locality": "cloud"},
        {"base_url": "https://cloud.example.test/v1"},  # still declared local
    ],
)
def test_the_strict_question_never_leaves_this_machine(monkeypatch, fields):
    def handler(request):
        raise AssertionError("asked")

    monkeypatch.setattr(brain, "probe_transport", httpx.MockTransport(handler))
    monkeypatch.setenv("OLLAMA_API_KEY", "placeholder")
    with pytest.raises(ValueError, match="only a local row"):
        brain.local_row_answer(local_row(**fields), seconds=2)


def test_the_strict_question_ends_with_a_body_that_only_trickles(monkeypatch):
    def trickle():
        for _ in range(100):
            time.sleep(0.02)
            yield b" "

    monkeypatch.setattr(
        brain,
        "probe_transport",
        httpx.MockTransport(lambda r: httpx.Response(200, content=trickle())),
    )
    assert brain.local_row_answer(local_row(), seconds=0.1) == brain.SILENT


@pytest.fixture
def loopback():
    """`loopback(answer)` starts a server on 127.0.0.1 that hands each request's
    first line and its connection to `answer`, and returns the port. For what a
    `MockTransport` stands in front of: headers on the wire, and the proxy."""
    servers = []

    def start(answer):
        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                first = self.rfile.readline().decode()
                while self.rfile.readline().strip():
                    pass
                try:
                    answer(first, self.wfile)
                except OSError:
                    pass  # the client hung up

        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_address[1]

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def http_answer(model):
    body = json.dumps({"data": [{"id": model}]}).encode()
    return b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)


@pytest.mark.parametrize(
    "start",
    [
        b"HTTP/1.1 200 OK\r\nX-Slow: ",  # the headers never end
        b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n",
        b"HTTP/1.1 200 OK\r\n\r\n",  # the body ends with the connection
    ],
    ids=["headers", "body", "body without a length"],
)
def test_the_strict_question_ends_on_time_however_slowly_it_is_answered(loopback, start):
    def trickle(first, out):
        out.write(start)
        for _ in range(150):  # 3 seconds, each pause far below the read timeout
            out.write(b" ")
            time.sleep(0.02)

    row = local_row(base_url=f"http://127.0.0.1:{loopback(trickle)}/v1")
    began = time.monotonic()
    assert brain.local_row_answer(row, seconds=0.3) == brain.SILENT
    assert time.monotonic() - began < 1.5


def test_a_local_row_is_never_asked_through_a_proxy(monkeypatch, loopback):
    """httpx would take the proxy from the environment (`trust_env`), and the
    proxy would get the row's key."""
    through_proxy = []

    def proxy(first, out):
        through_proxy.append(first)
        out.write(http_answer("llama3.1:8b"))

    address = f"http://127.0.0.1:{loopback(proxy)}"
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, address)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    server = loopback(lambda first, out: out.write(http_answer("llama3.1:8b")))
    row = local_row(base_url=f"http://127.0.0.1:{server}/v1")
    assert brain.local_row_answer(row, seconds=2) == brain.LISTED
    assert brain.local_row_gap(row) == ""
    assert through_proxy == []


def test_ollamas_latest_tag_is_the_same_model(monkeypatch):
    monkeypatch.setattr(
        brain, "probe_transport", httpx.MockTransport(models("nomic-embed-text:latest"))
    )
    assert brain.local_row_gap(local_row(model_id="nomic-embed-text")) == ""


def test_only_active_local_rows_are_asked(vendor):
    local_row("off", is_active=False)
    local_row("cloud", base_url="https://cloud.example.test/v1", locality="cloud")
    on = local_row("on")
    assert brain.dead_local_rows() == [(on, "server")]


def test_other_cloud_rows_and_the_test_mode_are_named(vendor, owner, settings, monkeypatch):
    monkeypatch.setenv("OTHER_KEY", "placeholder")
    other = local_row(
        "openai-mid",
        base_url="https://cloud.example.test/v1",
        api_key_env_var="OTHER_KEY",
        locality="cloud",
    )
    ModelTier.objects.create(provider=other, tier="mid")
    settings.AI_FAKE_PROVIDER = True
    _, text = run()
    assert "Açık olan başka bulut satırları (dokunulmadı): openai-mid" in text
    assert "AI_FAKE_PROVIDER=false" in text
    other.refresh_from_db()
    assert other.is_active


# --- --check


def test_check_takes_personal_data_from_an_unlisted_model_and_nothing_else(vendor, owner):
    run()
    vendor.calls.clear()
    owner.asked.clear()
    code, text = run("--check")
    assert code == 0 and "hiçbir şey değiştirilmedi" in text
    vendor.endpoints = [e for e in GOOD_LIST if e.model_id != brain.DAILY.model_id]
    code, text = run("--check")
    assert code == 1
    assert flags() == {**ON, "brain-daily": (True, False)}
    assert "kişisel veri izni kaldırıldı" in text
    assert vendor.calls == [] and owner.asked == []


def test_check_on_an_empty_installation_creates_nothing(vendor, owner):
    assert run("--check")[0] == 0
    assert not rows()


# --- state and month (D9)


def test_the_state_follows_the_rows(vendor, owner, monkeypatch):
    assert brain.state() == "none"
    local = local_row(name="still-here")
    monkeypatch.setenv("OLLAMA_API_KEY", "placeholder")
    assert brain.state() == "local"  # not "none": it may well answer
    run()
    assert brain.state() == "connected"
    ModelProvider.objects.filter(name="brain-daily").update(personal_data_allowed=False)
    assert brain.state() == "restricted"
    monkeypatch.delenv(brain.KEY_ENV)
    assert brain.state() == "none"
    monkeypatch.setenv("OTHER_KEY", "placeholder")
    local_row(
        "other",
        base_url="https://c.example.test/v1",
        api_key_env_var="OTHER_KEY",
        locality="cloud",
        input_price_per_mtok=1,
        output_price_per_mtok=1,
        ceiling_input_price_per_mtok=1,
        ceiling_output_price_per_mtok=1,
        max_output_tokens=100,
    )
    assert brain.state() == "other"
    assert local.pk


def spend(amount, purpose="chat"):
    ModelUsage.objects.create(purpose=purpose, estimated_cost=Decimal(amount), success=True)


def test_the_month_counts_the_gateways_calls_against_the_total():
    call_command("set_total_budget", "10", stdout=io.StringIO())
    spend("1.24")
    spend("5", "harness.implementation")
    month = brain.month()
    assert (month.spent, month.limit, month.percent) == (Decimal("1.24"), Decimal("10"), 12)
    assert not month.warning and not month.exhausted
    spend("6.76")
    assert brain.month().warning and not brain.month().exhausted
    spend("2")
    assert brain.month().exhausted
    AIBudget.objects.update(is_active=False)
    assert brain.month() is None


@pytest.mark.parametrize(
    ("now", "resets"),
    [
        (datetime(2026, 12, 23, 12, tzinfo=UTC), date(2027, 1, 1)),
        (datetime(2026, 2, 10, 12, tzinfo=UTC), date(2026, 3, 1)),
    ],
)
def test_the_reset_date_is_the_first_of_next_month(now, resets):
    call_command("set_total_budget", "0", stdout=io.StringIO())
    month = brain.month(now)
    assert month.resets_on == resets
    assert month.percent == 100 and month.exhausted
