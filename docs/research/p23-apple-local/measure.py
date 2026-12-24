"""Phase 23 D13 measurement: four purposes, the seeded prompts and the real
parsers, over the real helper. Invented Turkish text only. No database."""
import json, os, statistics, sys, time, collections
import django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")
django.setup()
import httpx
from ai_core.management.commands import seed_ai_defaults as seed
from assistant.intent import parse_intent
from assistant.task_draft import parse_task_draft
from memory.extraction import parse_candidates
from proactive import digest, number_check

URL = f"http://127.0.0.1:{os.environ['FRIDAY_MODEL_PORT']}/v1/chat/completions"
H = {"Authorization": "Bearer " + os.environ["FRIDAY_MODEL_TOKEN"]}

def ask(system, user, cap=512):
    body = {"model": "apple-on-device", "max_tokens": cap,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    t = time.monotonic()
    r = httpx.post(URL, json=body, headers=H, timeout=60)
    s = time.monotonic() - t
    if r.status_code != 200:
        return s, None, r.json()["error"]["code"]
    return s, r.json()["choices"][0]["message"]["content"], ""

def unfence(t):
    t = t.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1].rsplit("```", 1)[0]
    return t.strip()

INTENT = [  # (text, accepted intents)
 ("Yarın annemi aramayı hatırlat.", {"task_draft"}), ("Cuma günü faturayı ödemem lazım, not al.", {"task_draft"}),
 ("Pazartesiye kadar sunumu bitirmem gerekiyor, görev ekle.", {"task_draft"}), ("Bana süt almayı hatırlat.", {"task_draft"}),
 ("Toplantı notlarını temizleme işini listeme yaz.", {"task_draft"}), ("15 Ocak için diş randevusu görevi oluştur.", {"task_draft"}),
 ("Selam, nasılsın?", {"chat"}), ("Kahveyi şekersiz içerim.", {"chat"}), ("Bana kısa bir fıkra anlat.", {"chat"}),
 ("Fransa'nın başkenti neresi?", {"chat"}), ("Bugün çok yoruldum.", {"chat"}), ("Teşekkürler, bu kadar yeter.", {"chat"}),
 ("Python'da liste nasıl ters çevrilir?", {"chat"}), ("Yağmur neden yağar?", {"chat"}),
 ("Benim en sevdiğim kahve hangisiydi?", {"memory_query"}), ("Geçen ay hakkımda ne not almıştın?", {"memory_query"}),
 ("Doğum günümü hatırlıyor musun?", {"memory_query"}), ("Hangi projede çalıştığımı biliyor musun?", {"memory_query"}),
 ("Bilgi tabanındaki kira sözleşmesini özetle.", {"knowledge_query"}), ("Yüklediğim kullanım kılavuzu garanti için ne diyor?", {"knowledge_query"}),
 ("Belgelerimde iade koşulları nasıl geçiyor?", {"knowledge_query"}), ("Dokümanlara göre yedekleme ne sıklıkta yapılıyor?", {"knowledge_query"}),
 ("Notlarımı Obsidian kasasına aktar.", {"tool_request"}), ("Vault export çalıştır.", {"tool_request"}),
]
REF = "\n\nReference date (today, in the user's own local timezone): 2027-01-13."  # a Wednesday
DRAFT = [  # (text, title words any-case, due)
 ("Yarın annemi aramayı hatırlat.", "ara", "2027-01-14"), ("Cuma günü faturayı ödemem lazım, not al.", "fatura", "2027-01-15"),
 ("Bana süt almayı hatırlat.", "süt", None), ("15 Şubat için diş randevusu görevi oluştur.", "diş", "2027-02-15"),
 ("Haftaya bugün araba muayenesini hatırlat.", "muayene", "2027-01-20"), ("Çiçekleri sulamayı unutma, listeye yaz.", "çiçek", None),
 ("Öbür gün kargoyu teslim al diye not düş.", "kargo", "2027-01-15"), ("3 Mart 2027'ye pasaport yenileme görevi ekle.", "pasaport", "2027-03-03"),
 ("Bugün akşam kitabı iade etmem lazım, hatırlat.", "kitab", "2027-01-13"), ("Pazartesi toplantı odasını ayırtmayı hatırlat.", "oda", "2027-01-18"),
 ("Balkon ışığını değiştirme işini not al.", "balkon", None), ("Ayın sonuna kadar vergi evrakını hazırlayacağım, görev yaz.", "vergi", "2027-01-31"),
]
EXTRACT = [  # (owner messages, key words one candidate must contain, or None = nothing to keep)
 (["Kahveyi her zaman şekersiz içerim, bunu aklında tut."], "şekersiz"),
 (["Yeni proje için PostgreSQL kullanmaya karar verdik."], "postgresql"),
 (["Kızımın piyano kursu her salı saat 17:00'de."], "piyano"),
 (["Raporları kısa maddeler halinde görmeyi tercih ederim."], "madde"),
 (["Fıstığa alerjim var, tarif önerirken dikkat et."], "fıstı"),
 (["Selam, bugün hava nasıl?"], None), (["Teşekkürler, iyi geceler."], None), (["2 artı 2 kaç eder?"], None),
 (["Haftada üç gün evden çalışıyorum: pazartesi, çarşamba, cuma."], "evden"),
 (["Arabamı aralık ayında sattım, artık bisikletle gidiyorum."], "bisiklet"),
]
def facts(*rows, day="2027-01-13 (Çarşamba)"):
    return f"<{digest.FENCE}>\ntarih: {day}\n" + "\n".join(rows) + f"\n</{digest.FENCE}>"
DIGEST = [
 facts("[Takvim]", "- Bugünkü etkinlikler: 2", "  - Ekip toplantısı 10:00", "  - Diş randevusu 15:30"),
 facts("[Onaylar]", "- Bekleyen onaylar: 3", "[Görevler]", "- Bugün biten görevler: 1", "  - Fatura öde"),
 facts("[Görevler]", "- Geciken görevler: 4", "  - Kitabı iade et", "  - Rapor taslağı"),
 facts("[Takvim]", "- Bugünkü etkinlikler: 0", "[Onaylar]", "- Bekleyen onaylar: 0"),
 facts("[Sistem]", "- Başarısız işler: 1", "  - Gece yedeği", "[Takvim]", "- Bugünkü etkinlikler: 1", "  - Proje sunumu 14:00"),
 facts("[Hafıza]", "- Onay bekleyen anılar: 7", "[Görevler]", "- Bugün biten görevler: 2", "  - Kargoyu teslim al", "  - Annemi ara"),
 facts("[Takvim]", "- Bugünkü etkinlikler: 3", "  - Kahvaltı 09:00", "  - Bütçe görüşmesi 11:30", "  - Spor 19:00", "[Onaylar]", "- Bekleyen onaylar: 2"),
 facts("[Dağıtımlar]", "- Son dağıtımlar: 1", "  - deneme-uygulama 08:15", "[Görevler]", "- Geciken görevler: 1", "  - Balkon ışığı"),
]
out = collections.defaultdict(list)
def add(purpose, text, s, answer, err, ok, note=""):
    out[purpose].append((s, err, ok, note))
    print(f"{purpose:18} {s:5.2f}s {'OK ' if ok else 'BAD'} {err or note} | {text[:48]!r} -> {(answer or '')[:170]!r}")

ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 1
for _ in range(ROUNDS):
    for text, want in INTENT:
        s, a, e = ask(seed.FRIDAY_ROUTER_INTENT_V1, text, 128); ok, note = False, ""
        if a is not None:
            try: parse_intent(a); strict = True
            except Exception: strict = False
            try: got = parse_intent(unfence(a))["intent"]; ok = strict and got in want; note = got + ("" if strict else " (fenced)")
            except Exception as x: note = "parse:" + str(x)[:50]
        add("router.intent", text, s, a, e, ok, note)
    for text, word, due in DRAFT:
        s, a, e = ask(seed.FRIDAY_ROUTER_TASK_DRAFT_V1 + REF, text, 128); ok, note = False, ""
        if a is not None:
            try:
                p = parse_task_draft(unfence(a)); d = p["due_date"].isoformat() if p["due_date"] else None
                ok = word in p["title"].lower() and d == due; note = ("fenced " if a.strip()[:1]!="{" else "") + ("content-ok" if ok else f"due {d} want {due}"); ok = ok and a.strip()[:1]=="{"
            except Exception as x: note = "parse:" + str(x)[:50]
        add("router.task_draft", text, s, a, e, ok, note)
    for msgs, key in EXTRACT:
        s, a, e = ask(seed.FRIDAY_MEMORY_EXTRACTION_V2, "\n".join(msgs), 512); ok, note = False, ""
        if a is not None:
            try:
                c = parse_candidates(a); src = " ".join(msgs)
                quoted = [x for x in c if x["quote"] in src and len(x["quote"]) >= 12]
                ok = (not c) if key is None else (len(c) == len(quoted) and any(key in x["content"].lower() for x in quoted))
                note = f"{len(c)} candidates, {len(quoted)} quoted"
            except Exception as x: note = "parse:" + str(x)[:50]
        add("memory.extraction", msgs[0], s, a, e, ok, note)
    for f in DIGEST:
        s, a, e = ask(seed.FRIDAY_PROACTIVE_DIGEST_V1, f, 400); ok, note = False, ""
        if a is not None:
            t = digest.clean_text(a, max_chars=1200); ok = bool(t) and number_check.passes(t, number_check.allowed_numbers(f)); note = "numbers ok" if ok else "number check failed"
        add("proactive.digest", f.split("\n")[2], s, a, e, ok, note)
print("\nSUMMARY")
for p, rows in out.items():
    t = sorted(r[0] for r in rows); errs = collections.Counter(r[1] for r in rows if r[1])
    print(f"{p:18} n={len(rows)} ok={sum(r[2] for r in rows)} errors={dict(errs)} p50={statistics.median(t):.2f}s p95={t[int(len(t)*.95)-1]:.2f}s max={t[-1]:.2f}s")

import collections as c
print(c.Counter(r[3] for r in out["router.task_draft"]))
long = "Bu, uzun bir deneme metnidir ve hiçbir gerçek bilgi içermez. " * 280
s_, a, e = ask("Metni tek Türkçe cümleyle özetle.", long, 100); print("long", len(long), "chars", f"{s_:.2f}s", e or a[:80])
s_, a, e = ask("Metni tek Türkçe cümleyle özetle.", long*3, 100); print("too long", f"{s_:.2f}s", e or a[:80])
for t in ["Yarın annemi aramayı hatırlat.", "Kahveyi şekersiz içerim."]:
    r=[ask("Kısa ve Türkçe yanıt ver.", t, 100) for _ in range(6)]
    print(t, [(x[2] or x[1][:50]) for x in r])
