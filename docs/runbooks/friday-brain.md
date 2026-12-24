# Runbook — connect Friday's brain with one command

Phase 23 D4–D7 and D9 (`docs/prompts/phase-23-awakening/brief.md`). For the
owner's Mac.

```bash
make friday-brain
```

Without a brain Friday opens but cannot answer. This command connects one, and
later changes the monthly limit or the key. It asks its questions in Turkish, in
your terminal, and can be stopped at any point and run again: it goes on with
what is missing.

## Before you start

1. Open an account at `https://openrouter.ai` and add some credit. You sign in
   and pay there yourself.
2. Create a key at `https://openrouter.ai/keys` and copy it. Optional, and a good
   second guard: give the key a limit of 10 USD a month on that page.
3. Paste the key **only into the terminal**, when the command asks. Never into a
   chat, an e-mail or a file.

## What you see

| Step | What happens |
|---|---|
| "1/4 Bilgisayar kontrol ediliyor" | Docker is opened if it is off. |
| "2/4 OpenRouter anahtarı" | Paste the key and press Enter. Nothing appears while you type or paste. With a key already stored, **Enter alone keeps it**. |
| "3/4 Friday'in çekirdeği bu ayarla açılıyor …" | The main server restarts with the key, then its helpers. |
| "4/4 Beyin ayarları" | The questions and checks below. |

In step 4:

1. **"Aylık sınır [10 $]:"** The most Friday may spend in one calendar month, over
   everything it pays for. Enter keeps the number in brackets; `20` or `12,50`
   changes it; write `1000`, not `1.000`. When it is reached, paid calls stop until the 1st of the next
   month.
2. **Checks.** Models that cannot answer any more are listed ("Yanıt veremeyen
   yerel satır: …"). They are switched off with your `evet`. If you use such a
   local server and it is only closed, open it first and run the command again. OpenRouter's public list must say that each model runs on a
   server that keeps nothing. The key's own limit is shown.
3. **The text to read.** It says what is sent, where, what "saklanmaz" rests on
   and what never leaves the Mac.
4. **"Kabul ediyorsan evet yaz:"** Type `evet`. Anything else ends the command;
   nothing was sent.
5. **The trial.** Each model gets one small fixed message without anything
   personal: "merhaba", and for the memory search three Turkish sentences.
   Usually less than a cent together, three at the very most. You see the answer,
   the server and the cost. OpenRouter does not always name the server; then the
   line says "adı bildirilmedi". That is no failure: the request itself allowed
   only the servers listed below. A name that is not on the list is one.
6. **"Beyin bağlı."** Then `make friday`, and ask Friday something. If no
   browser is paired yet, the last line says `make friday-pair` instead: without
   one there is no page to ask on (`docs/runbooks/friday-start.md`, "The first
   browser").

A model is switched on, and allowed to see personal data, only after its trial
passed. One that failed stays off and the others work. A model that already
worked stays on when only a passing trouble (too busy, no answer, a server fault)
or this month's spent limit stopped its new trial.

## Everyday use

- **Raise or lower the limit:** `make friday-brain`, Enter at the key, the new
  number. No second trial.
- **A new key:** `make friday-brain`, paste it. Every model is tried once more.
- **What it costs:** the HUD and the chat show "Bu ay 1,24 $ / 10 $". From 80 %
  they say so in words. Coding jobs (harness) use their own keys and limits and
  are not in this number.
- **Look at the no-retention list again** (say, every few months):

  ```bash
  docker exec -it friday-web-1 uv run python manage.py setup_brain --check
  ```

  It sends nothing of yours. A model that is no longer on the list loses the
  permission to see personal data; nothing else changes. If the list cannot be
  read, nothing changes at all.

## What goes where

| | |
|---|---|
| Sent | what you write to Friday and that chat's history; when you ask about an old chat, short pieces found in your old chats; what you say, as text; with every chat in the web app, your core blocks ("Çekirdek bloklar" under "Hafıza": who Friday is, you, your focus, projects and preferences; not the ones you marked private; chats from other channels, such as Telegram, leave out the ones about you and your preferences); approved normal memories and normal documents; personal information Friday reads for you (calendar, mail, later the text on the screen); an attached file you allowed for the cloud |
| Sent at night, to learn | raw text you have **not approved yet**, from the learning sources you switched on: calendar, Git commits, harness jobs, Claude Code sessions, Codex sessions, the Obsidian inbox. The page "Öğrenme kaynakları" shows which are on |
| To | Anthropic's Claude Haiku 5.5 and Sonnet 5.6, and Amazon's Titan for searching memories; on Amazon Bedrock and Google Vertex servers, through OpenRouter |
| Never | memories, notes and documents you marked private; a file you did not allow for the cloud, and the chat about it; screenshots; voice recordings |

Every request says "keep nothing, do not train on this" and names the servers it
may go to; if none fits, it fails instead of going elsewhere. **That they really
keep nothing is OpenRouter's, Amazon's and Google's promise. Friday cannot check
it.**

A chat you marked private is still answered by these models. Private there means
that Friday learns nothing from it.

A chat with a file you did not allow for the cloud is answered only by a model on
this Mac, from that message on. Without one it stops there; start a new chat.

Notes marked private are learned from only by a model on this Mac. Without one
they wait, and after the retention period (30 days, 14 in a firm workspace) they
expire without being learned from.

## Where the key is

Only in `deploy/docker/.env`, readable by you alone, and in the running
containers. The command never shows it, never puts it on a command line and never
writes it to a log. The file is replaced in one step; if anything goes wrong
before that, the old one is still there, untouched.

To remove the key: delete the text after `OPENROUTER_API_KEY=` in that file, then
`make friday-stop` and `make friday`. Delete it at OpenRouter too.

## When something is wrong

Every ending names one next step.

| Message | Meaning and what to do |
|---|---|
| "Bu bir OpenRouter anahtarı değil: …" | A key starts with `sk-or-` and has no space. After three wrong ones the command ends; nothing changed. |
| "Bu pencerede yazılanı gizleyemiyorum; anahtarı istemedim." | Use the Mac's own Terminal app. |
| "Anahtar kaydedilemedi; ayar dosyası olduğu gibi duruyor." | The disk is full, or `deploy/docker/.env` belongs to another user. |
| "Ana sunucu sağlıklı açılmadı. …" | `make logs`, last lines of `web`. The key is stored; run the command again and press Enter. |
| "OpenRouter anahtarı kabul etmedi; hiçbir şey gönderilmedi." | The key was deleted or mistyped. Paste a new one. |
| "… listesi okunamadı; hiçbir izin değişmedi." | No internet, or OpenRouter is away. Try again later. |
| "… saklama yapmayan sunucular listesinde yok" or "… veri saklayabiliyor" | OpenRouter changed something. That model stays off, or loses personal data. Do not force it; ask for the row to be looked at. |
| "olmadı, satır kapalı kaldı. Neden: …" | The trial of one model failed; the reason follows and says what to do: add credit or raise the limit you put on the key ("bakiye yok ya da …"), raise the key's own limit ("kendi sınırı doldu"), or wait ("izinli bir sunucu yok", "geçici bir sorun"). |
| "Friday'in yeni sürümü henüz tam açılmamış; …" | Friday was updated but not started since. Run `make friday`, then this command. |
| "Friday'in veritabanı kontrol edilemedi." | The database or the main server did not answer. The cause is at the end of `start.log`; run the command again. |
| "Uyarı: deneme modu açık (AI_FAKE_PROVIDER)…" | Friday may give made-up test answers. Set `AI_FAKE_PROVIDER=false` in `deploy/docker/.env`, then run this command again. |
| "Friday'in bir komutu başka bir pencerede zaten çalışıyor." | Wait for the other window. |

In Friday itself:

| Message | Meaning |
|---|---|
| "Bu ayın harcama sınırına (10 $) gelindi. …" | Wait for the 1st, or raise it with `make friday-brain`. |
| "Beyin bağlı değil; …" | Run `make friday-brain`. |
| "Bulut beyni bağlı değil; yalnızca bu Mac'teki bir model yanıtlayabilir. …" | Not an error. Without a working local model Friday cannot answer; run `make friday-brain` to connect the cloud brain. |
| "Bu Mac'teki model art arda hata verdi; …" | The chat may only use a model on this Mac and that model failed several times. Wait a minute; check that it is open. |
| "Bu Mac'teki model yanıt vermedi. …" | You use only a local model and it is closed or slow. Open it, or connect the brain. |
| "Bu sohbette buluta göndermemeyi seçtiğin bir dosya var; …" | Only a model on this Mac may go on with this chat, and none answers. Start a new chat. |
| "OpenRouter hesabında bakiye kalmamış ya da …", "Anahtarın … kendi sınırı dolmuş …" | Add credit, or raise the key's limit, at OpenRouter. |
| "Beyin bağlı ama kişisel veriye izinli değil; …" | `--check` took the permission away. Run `make friday-brain`. |

The number in `make: *** [friday-brain] Error N`: 20 no terminal, or typing
cannot be hidden; 21 no valid key; 22 the key could not be stored; 23 the setup
did not finish; 24 `make friday` has to run first; the others are those of `docs/runbooks/friday-start.md`.

## For the person who maintains it

- `manage.py setup_brain [--limit N] [--new-key] [--check]` in `web` does step 4.
  Without a terminal it creates the rows and runs the checks, but asks for no
  consent, sends nothing and allows nothing.
- `manage.py preflight` has the row `brain`: the stored state, without network.
- Audit actions: `ai_core.brain_row_set`, `ai_core.brain_checked`,
  `ai_core.brain_consent`, `ai_core.brain_trial`,
  `ai_core.provider_personal_data_set`, `ai_core.total_budget_set`.
- Log: `~/Library/Logs/Friday/start.log` (shared with `make friday`). The
  questions and answers of step 4 are not in it.

## Rollback

One model off, without touching the others (in `web`; the rows are
`brain-daily`, `brain-strong`, `brain-embedding`):

```bash
docker exec -it friday-web-1 uv run python manage.py \
  set_provider_personal_data brain-daily --deny --deactivate
```

A local model the setup switched off comes back with the line it printed:

```bash
docker exec -it friday-web-1 uv run python manage.py \
  set_provider_personal_data <name> --allow --activate
```
