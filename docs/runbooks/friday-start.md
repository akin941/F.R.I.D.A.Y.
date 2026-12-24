# Runbook — start and stop Friday with one command

Phase 23 D8 (`docs/prompts/phase-23-awakening/brief.md`). For the owner's Mac.
Three commands, typed in a terminal in the Friday folder:

```bash
make friday         # start everything, or bring it up to date
make friday-pair    # once per browser: a code that lets it open Friday
make friday-stop    # stop everything; no data is touched
```

Running any of them twice is safe. Friday does not start at login (owner decision),
and nothing it starts listens beyond `127.0.0.1`. The messages are in Turkish
and end with exactly one next step, "Sıradaki adım: …".

The script is `deploy/host/friday_start.py` (standard library only, macOS's own
Python is enough). `make up`, `make up-local-tls` and `make up-mac-server` stay
as they were.

## Before the first run

- Docker Desktop (or OrbStack) is installed and was opened once.
- Node.js 24 is installed.
- `frontend/.env.local` exists (`cp frontend/.env.example frontend/.env.local`).

`deploy/docker/.env` and the loopback certificate are created when missing,
as `make up-local-tls` does.

To see what would happen without changing anything:

```bash
make friday FRIDAY_ARGS=--dry-run
```

**The first run is the slow one.** Nothing is recorded yet, so it prepares the
backend image, restarts the containers, reinstalls the web UI's packages and
builds it: this takes several minutes and needs the network. Later runs do only
what changed.

## What `make friday` does

1. **"Bilgisayar kontrol ediliyor".** Less than 3 GB of free disk stops the
   command, less than 10 GB is a note; so is low memory, which is never the next
   step. If Docker is off, it is opened and gets three minutes.
2. **"Friday'in çekirdeği başlatılıyor".** The containers of `compose.yml` +
   `compose.local-tls.yml`.
   - The image is built only when `Dockerfile.dev`, `backend/uv.lock` or
     `backend/pyproject.toml` changed.
   - After a new commit, `web` restarts first: its start command runs `migrate`
     and `seed_ai_defaults`. Only when it is healthy do `worker`,
     `node-gateway` and `channels` restart. If `web` does not become healthy
     within five minutes, they are left as they are and the command fails.
   - "New commit" means `git rev-parse HEAD`. After an uncommitted change to
     backend code, restart the worker yourself.
   - A changed `Caddyfile.local` needs `make up-local-tls`, as before.
3. **"Arayüz hazırlanıyor".** `npm ci` only when `package-lock.json` changed,
   `next build` only when something in `frontend/` that reaches the build changed
   (`.env.local` counts; documents and `e2e/` do not). Then `next start` on
   `127.0.0.1:3001`. A server that already serves the current build is kept.
   Otherwise it is stopped **before** the install and the build, so the page is
   away for those minutes. The previous build (and, with a new lock file, the
   previous `node_modules`) waits in `frontend/.friday-previous/`; if anything
   fails, or you press Ctrl-C, it comes back and is served again. After a power
   cut the next `make friday` puts it back.
4. **"Ses".** Starts speaches on `127.0.0.1:8000` if it is installed
   (`docs/runbooks/voice-setup.md` §1) and `VOICE_API_KEY` is set. On an 8 GB Mac
   you can leave it off: `FRIDAY_START_VOICE=false` in `deploy/docker/.env`, or
   for one run `FRIDAY_START_VOICE=false make friday`. This does not stop a
   server that already runs. Only the line in the file reaches the setup page.
5. **"Mac'in kendi modeli"** (off by default, see below).
6. **"FridayNode".** Opens the app if it is installed, and says until when its
   signature is valid. If the app did not open, it says so ("FridayNode
   açılmadı"). To leave the app out, put `FRIDAY_START_MAC_APP=false` in
   `deploy/docker/.env` (or in front of the command, for one run): it is then
   not opened and nothing is said about its signature. An app that is already
   open stays open. After a change of either line, `make friday` restarts the
   containers once, so that the setup page knows.

Then it opens `http://localhost:3001` and prints the summary. A problem with the
voice or the Mac app is a note ("Not: …"), never a failure. The one next step is
the most important one: a problem of the core, then no paired browser
(`make friday-pair`, below), then a missing brain (`make friday-brain`,
`docs/runbooks/friday-brain.md`), then the rest.

## The first browser (`make friday-pair`)

Friday opens only in browsers you paired. A new one lands on `/enroll` and asks
for a code. With Friday running:

```bash
make friday-pair
```

It shows a code of eight digits in the terminal and opens
`http://localhost:3001/enroll`. Type the code there (with or without the space)
and press "Cihazı eşleştir". The code lives for five minutes and works once; a
new one is one command away. Do not share it: whoever enters it uses Friday as
you. A browser stays paired until you remove it on the page "Cihazlar", clear
its cookies or leave it unused for a long time. Each browser is paired by itself.

- Use the address with `localhost`, not `127.0.0.1`: the page refuses a code
  entered on another address.
- **No code is made without being asked for.** `make friday` only says that none
  is paired ("Not: Eşleşmiş bir tarayıcı yok; …"). A code made at every start
  would usually run out before anyone needed it, and would be a key to Friday on
  a screen nobody is looking at.
- The code is shown in the terminal only: it is not in `start.log`, in a file, on
  a command line or in the address that is opened. The command refuses to run
  without a terminal (exit 20), so its output cannot be sent to a file. Friday
  keeps a hash of the code and an audit entry (`accounts.pairing_code.issued`).
- **Why the short code works here:** the web page of `make friday` runs without a
  proxy, so the server does not learn the browser's address. The settings of this
  stack accept a PIN then; everything listens on `127.0.0.1` only. Where a
  PIN would be refused (the daily and home-server stacks), the command asks the
  server first and shows a strong code instead: longer, 30 minutes.
- Whether a browser is paired is asked with `manage.py pairing_status` in `web`:
  one line with a count and two yes/no answers, no names. If it cannot be asked,
  `make friday` says so and goes on. It counts any paired browser, also one on
  another device or one whose cookies were cleared; if the page asks for a code
  although nothing was said, run `make friday-pair`.
- All devices lost or cleared? The same command lets you in again.

### No owner yet

"Friday'in sahibi henüz tanımlı değil": a new, empty database has no owner
account. Create it once, with your own address, then run `make friday-pair`
again. It asks for a new password, which only Django's admin page uses:

```bash
docker exec -it friday-web-1 uv run python manage.py bootstrap_owner --email you@example.com
```

## The setup page (`/kurulum`)

"Kurulum" in the menu under "Ayarlar" (also linked from the spending line in
the HUD and, when something is wrong, in the chat). It shows brain, start,
voice, Mac app, Google and briefing as "Hazır", "Eksik", "Sorunlu" or "Kapalı",
and exactly one next step. Friday's core (brain, start) comes first, then voice
and the Mac app; in each group a fault comes before something not set up yet.
For the owner's web session only; it changes nothing and calls no model.

- It looks from inside the containers. It sees whether FridayNode is
  connected and when it last was, not whether the app is installed, open or
  validly signed: `make friday` says that.
- What you left off in `deploy/docker/.env` (`FRIDAY_START_VOICE=false`,
  `FRIDAY_START_MAC_APP=false`) says "Kapalı" and is never the next step; if it
  runs all the same, "Hazır". A switch given for one run only is not seen: then
  the voice says "Sorunlu".
- "Ses" is "Hazır" only when the local speech server names the configured models
  in its own list. The page asks it with `VOICE_API_KEY`; a refused key, a
  missing model, silence and an answer it does not understand are told apart. A
  cloud speech service is not asked, and the page says so.
- Google and the spoken briefing say "Sonraki aşamada gelecek" and are never
  the next step.
- The answers of Redis, the worker, the node gateway and the speech server are
  at most 15 seconds old, after "Yeniden bak" at most 2
  (`backend/config/setup_page.py`).

## "Tanışalım" (`/tanisalim`)

Ten fixed questions, one at a time, linked from `/kurulum` and from the memory
page. For the owner's web session only; no model is called.

- Each answer is an ordinary memory proposal in the owner's personal workspace.
  Nothing is approved here: the last screen links to the memory page, where each
  one is approved, edited or rejected.
- Every question can be skipped, and saved answers stay. The page opens after
  the last answered question; there is no separate record of progress. It
  recognises an answer by its title ("Tanışalım: …"), so a renamed one counts as
  not answered.
- Answering again changes the proposal that still waits. An approved memory is
  never changed from here: a new answer is a new proposal, and the old one stays
  until you forget it on the memory page. If you go back to the approved answer
  in the same words, the other one that still waits is withdrawn (deleted, so it
  can be proposed again later) and the page says so. An answer you rejected or
  forgot is not proposed again in the same words.
- An approved memory is not part of every chat. For the form of address and the
  reply style, the last screen therefore offers "Her web sohbetine ekle": it
  shows one line and, on that click only, writes it to your `preferences` core
  block (`/memory/core-blocks`), in place of its own earlier line. That does not
  wait for the memory's approval. The line goes to the cloud with every web chat;
  voice through the Mac app, Telegram and the other channels do not read this
  block. Not offered for private answers. Rejecting or forgetting the memory does
  not remove the line; do that on the core-block page.
- An answer kept private never goes to the cloud, so Friday cannot use it when it
  answers. The question about other people starts as private.
- The quiet-hours answer does not change any setting. A separate button on that
  screen shows the current value and writes the hours to the heartbeat ("Nabız",
  also on `/today`). It never switches the heartbeat on or off, and the morning
  digest does not follow these hours.
- The questions are in `backend/memory/intro.py`, their words in `tr.intro`.

## The Mac's own model (off by default)

macOS 27 has a language model of its own. Friday can reach it through a small
program, `node/friday-model`. **Leave it off for now:** in the measurement of
2026-12-24 it was not reliable enough in Turkish for any of Friday's tasks
(ADR-023, "Phase 23 branch 7"), so nothing uses it. It also needs about 1.8 GB of
memory while it answers.

To try it:

1. Apple Intelligence is on in System Settings and its model is downloaded. That
   is your decision: Friday never switches it on and never downloads anything.
2. `FRIDAY_START_APPLE_MODEL=true` in `deploy/docker/.env`, then `make friday`.
   The first time, it makes a token (`APPLE_LOCAL_API_KEY` in the same file),
   builds the program with Xcode's `swift` and restarts the containers once.
3. The row `apple-local` appears in the admin, inactive. Once you activate it,
   `manage.py preflight` can include it. It serves nothing else.

The program listens on `127.0.0.1:8007` only and refuses every request without the
token. It does not start at login. To switch it off, set the line to `false`: from
then on `make friday` does not start it. `make friday-stop` ends one that runs.

| Message | Meaning and what to do |
|---|---|
| "Mac'in kendi modeli kapalı, çünkü Apple Intelligence açık değil." | Your decision, in System Settings. Friday runs without it. |
| "Mac'in kendi modeli henüz hazır değil…" | macOS may still be downloading it. Try `make friday` later. |
| "Mac'in kendi modeli başlamadı: yardımcı program derlenemedi." | Xcode or its command line tools are missing or too old for macOS 27; details at the end of `start.log`. |
| "8007 numaralı kapıyı başka bir program kullanıyor…" | `lsof -i :8007` names it. |

## What `make friday-stop` does

Stops the web UI, speaches and the Mac's own model, quits FridayNode and stops the containers.
Containers are only stopped: no container and no volume is removed. Docker
itself stays open; quit it from its own menu if you need the memory.

## When something is wrong

| Message | Meaning and what to do |
|---|---|
| "Docker üç dakika içinde hazır olmadı." | Look at the Docker window (an update or a question may wait there), then `make friday`. |
| "Ana sunucu sağlıklı açılmadı. Yardımcı servislere dokunmadım." | Usually a failed migration. `make logs`, last lines of `web`. |
| "Yeni arayüz derlenemedi; önceki sürüm geri açıldı." | Friday works with the previous web UI. The reason is at the end of `start.log`; every `make friday` tries again. |
| "3001 numaralı kapıyı başka bir program kullanıyor; onu kapatmadım." | `lsof -i :3001` names it. A `next dev` server counts as another program. So does Friday's own server if `state.json` was deleted: then end it with `kill <pid>`. |
| "Arayüz klasöründe başka bir Next.js programı çalışıyor…" | A `next dev`, `next build` or second `next start` of this folder runs, on any port. A build would move its files away, so nothing was built. Close it, then `make friday`. |
| "Docker açık ama yanıt vermiyor; çekirdeğin kapanıp kapanmadığına bakamadım." | From `make friday-stop`: the web UI, voice and app were handled, the containers may still run. Quit and reopen Docker, then `make friday-stop`. |
| "8000 numaralı kapıyı başka bir program kullanıyor…" | The same for the voice; the rest of Friday runs. |
| "Bu bilgisayardaki Friday başka bir klasörden kurulmuş; ona dokunmadım." | The running containers belong to another copy of the repository. Run the command there. |
| "Friday şu an başka bir düzenle çalışıyor (…)." | The daily or home-server stack runs. `make friday-stop` first if you want to leave it. |
| "Eşleşmiş bir tarayıcı yok; açılan sayfa senden bir kod isteyecek." | `make friday-pair`, then type the code on the page. |
| "Eşleşmiş bir tarayıcı olup olmadığına bakamadım. …" | Friday runs; only this question got no answer. If the page asks for a code: `make friday-pair`. |
| "Friday şu an çalışmıyor ya da henüz tam açılmadı." | From `make friday-pair`: run `make friday`, wait for its end, then again. |
| "Friday yanıt vermedi; kod alamadım." | The same; the reason is at the end of `start.log` or in `make logs`. |
| On `/enroll`: "Bu kod yanlış, süresi dolmuş ya da daha önce kullanılmış. …" | The page does not say which, on purpose. Check the digits, or take a new code. Five wrong tries end every open PIN. |
| On `/enroll`: "Çok fazla deneme yapıldı. …" | Wait a few minutes, then a new code. |
| "Beyin bağlı değil; Friday açılır ama sorularını yanıtlayamaz." | No OpenRouter key is stored: `make friday-brain`. |
| "Friday'in bir komutu başka bir pencerede zaten çalışıyor." | `make friday`, `friday-stop`, `friday-brain` or `friday-pair` runs in another window. Wait for it. |

The number in `make: *** [friday] Error N`:

| N | Meaning |
|---|---|
| 1 | an unexpected error (details in `start.log`), or a process that would not close |
| 10 | Docker is missing or does not answer; after `make friday-stop`: the containers could not be checked |
| 11 | not enough disk space |
| 12 | the containers could not be built, started or stopped |
| 13 | `web` is not healthy |
| 14 | the web UI could not be built or started (the previous one may be running), or another Next.js program works in `frontend/` |
| 15 | another program holds port 3001 |
| 16 | the containers belong to another folder or another mode |
| 17 | the command already runs |
| 20 | `make friday-pair` without a terminal |
| 24 | `make friday-pair` while Friday does not run |
| 25 | `make friday-pair` without an owner account |
| 26 | `make friday-pair` got no code from the server |
| 130 | interrupted |

### FridayNode: "imzasının süresi … günü doldu"

A free Apple account signs the app for seven days. Build and install it again:
`node/friday-node/scripts/build-sign-local.sh --install`
(`docs/runbooks/mac-session-handoff.md`). Until then macOS may refuse to open it
("FridayNode açılmadı: imzasının süresi … günü doldu."); everything else works.
The same command installs the app the first time. If you do not want to renew it
every week, leave it off: `FRIDAY_START_MAC_APP=false` in `deploy/docker/.env`.

## Files

| Path | Content |
|---|---|
| `~/Library/Application Support/Friday/start/state.json` | what was last built and started, and the pids of the web UI, speaches and the Mac's own model; deleting it means a full first run |
| `~/Library/Logs/Friday/start.log` | the commands and their output |
| `~/Library/Logs/Friday/frontend.log`, `speaches.log` | the two servers |
| `~/Library/Application Support/Friday/apple-model/`, `~/Library/Logs/Friday/apple-model.log` | the program for the Mac's own model and its log (no text of any request) |

Values from `deploy/docker/.env` and `frontend/.env*`, and environment variables
whose name contains KEY, SECRET, TOKEN or PASSWORD, are never printed and are
replaced with `[gizli]` in `start.log`. The limit: a value shorter than 6
characters is not replaced (it would match ordinary words), and a value that a
program prints in another form (encoded, or cut in pieces) is not recognised.
`start.log` is readable by you only; look through it before you share it. The two
servers write `frontend.log` and `speaches.log` themselves, without this filter.
A process is ended only if its pid,
start time, command and working folder all show that it is Friday's.

Each image build leaves the previous image behind. The command never cleans up
Docker for you; `docker image prune` removes untagged leftovers (of every
project on this Mac) and no volume.

## Rollback

Nothing needs undoing: the containers and the volumes are the same ones.

```bash
make friday-stop
make up-local-tls
cd frontend && npx next start -H 127.0.0.1 --port 3001
```

A later `make friday` recognises a server started this way and takes it over.
