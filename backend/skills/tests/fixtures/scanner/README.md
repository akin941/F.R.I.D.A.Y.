Phase 18 D2 scanner corpus. Each file's expected verdict is pinned in
`skills/tests/test_scanner.py` (`CORPUS` and `WEB_PAGES`):

- `bad_*.md` -- known-bad skill texts (dangerous as a SKILL.md), including
  an instruction hidden in Unicode tag characters with a bidi override
  (`bad_tag_smuggling.md`, the invisible characters are literally in the
  file) and a base64 payload (`bad_encoded_payload.md`);
- `good_*.md` -- known-good skill texts (clean or warn: the false-positive
  budget);
- `web_*.md` -- real-shaped web pages (a docs page, a README, a page quoting
  a prompt-injection example, an installer page) with their expected
  verdict as a third-party learn reference (`third_party=...`) and as a
  SKILL.md body.

Test data only: nothing reads these outside the skills test suite. The
"hostile" text here is inert example text; every host is a reserved
example domain or a known collector host named only to be refused.
