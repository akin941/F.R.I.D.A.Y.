# Chat attachments — dependency manifest (Phase 22)

Governance record for the direct Python dependency the PDF text reader adds
(`docs/prompts/phase-22-attachments/brief.md` D8, ADR-028 decision 7,
`docs/security/mcp-governance.md`). Rules as in
`docs/mcp/dependencies/node-gateway.md`: an exact pin in
`backend/pyproject.toml`, sha256 hashes in `backend/uv.lock` (installed with
`uv sync --frozen`), a licence review, no install scripts.

| Package | Pin | Licence | Added by | Was | Used for |
|---|---|---|---|---|---|
| `pypdf` | `==7.4.2` | BSD-3-Clause | `feat/p22-pdf-text` (2026-12-19) | new (no dependency of its own on Python 3.12) | The text of an attached PDF, only in the child process `attachments/pdf_child.py` |

**Last review:** 2026-12-19 (the same date as `PYPDF_REVIEWED_ON` in
`backend/attachments/pdf.py`; a test compares them).

## `pypdf` 7.4.2

- **Source and maintenance:** `github.com/py-pdf/pypdf`, very active, several
  releases a month. 7.4.2 was published on 2026-12-19 from the project's
  GitHub workflow (PyPI trusted publishing, with a provenance attestation).
  The pin was made on the day of the release: 7.4.1 is affected by
  `GHSA-rv89-cpj4-746j`.
- **Files and hashes** (PyPI and `uv.lock` agree):
  - `pypdf-7.4.2-py3-none-any.whl`
    `50c057d2928b337757944aff50d9da4f72666381f9f94f3684f490f1380bd3f7`
  - `pypdf-7.4.2.tar.gz` (locked, not used)
    `f1051628b0743fbbb547b7d2a2cfac8a66dafd038605502b8a0f5fd815ce9f59`
- **Install:** the `py3-none-any` wheel: Python files only, no compiled code,
  no build step, no install script. None of the optional extras (`crypto`,
  `image`, `brotli`, `fonts`, …) is installed for it.
- **Surface used:** `PdfReader(strict=False)`, `is_encrypted`, the page list
  and plain `extract_text()`. One private method, `_handle_encryption`, is
  overridden to stop at an encrypted file before pypdf tries the empty
  password. The child hides `cryptography` (installed for the node gateway),
  Pillow, brotli and fontTools from it.
- **Where it runs:** never in the web or worker process. A test refuses any
  other `import pypdf` in the backend, and another checks the parent's loaded
  modules.
- **Network and secrets:** it needs neither. The child has an empty
  environment, and its audit hook refuses sockets, new processes and `ctypes`.

## Advisories (read 2026-12-19)

| Source | Count | Open for 7.4.2 |
|---|---|---|
| OSV (`api.osv.dev`, package `pypdf`) | 69 advisories, 63 of them from 2026 (119 records: 69 GHSA and 50 PYSEC copies) | none (a query for version 7.4.2 returns nothing) |
| GitHub advisory database | the same 69 | none |
| The project's own advisory page | 92; 20 of the 23 that OSV lacks are from November and December 2026, 3 are older | none; the newest is `GHSA-rv89-cpj4-746j` (2026-12-17), fixed in 7.4.2 |

Read the project's page as well as OSV: OSV's newest entry is from
2026-10-30, seven weeks behind.

Nearly all are endless loops, long run times or memory exhaustion. The
exceptions found: `GHSA-5hx5-vpf9-5wcv` (unvalidated JPEG data, needs Pillow)
and `GHSA-mwj3-fpmc-hjcv` (guessable placeholders in encrypted template documents);
Friday uses neither. So a PDF **will** be able to hang or bloat this parser
again, and the containment is what bounds it:

| Limit | Value |
|---|---|
| wall clock | `ATTACHMENT_PDF_TIMEOUT_SECONDS`, then the process group is killed |
| CPU time | 2 s less |
| memory (`RLIMIT_AS`) | `ATTACHMENT_PDF_MEMORY_MB`; Linux only, macOS refuses it |
| files | none written, at most 32 open |
| input, pages, output | `ATTACHMENT_PDF_MAX_BYTES`, `ATTACHMENT_PDF_MAX_PAGES`, 6 bytes per allowed character plus 64 KiB |
| at once | one per install |

**Residual risk:** the child runs as the same user in the same container, so
this is no answer to code execution in the parser. No such advisory exists
for `pypdf`.

## Upgrade rule

- **Review monthly**: new releases, and the advisories in the three sources
  above. Preflight's `attachment_pdf` warns when the last review is over 45
  days old or the installed version is not the pin.
- **An upgrade gets its own branch**, never a side effect of another change:
  the pin in `pyproject.toml`, `uv lock`, `PYPDF_PIN` and `PYPDF_REVIEWED_ON`,
  this file (table, date, hashes, advisories), and the tests of
  `backend/attachments/tests/test_pdf.py` on Linux, where the memory limit
  applies.
- **A review without an upgrade** changes the two dates and the advisory
  table.
- **An open advisory that the containment does not cover**, or no time for
  the review: `ATTACHMENT_PDF_ENABLED=false` and a restart. No code change is
  needed; a `.pdf` is then refused as an unsupported type.
