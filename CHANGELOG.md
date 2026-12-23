# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[SemVer](https://semver.org/) (pre-1.0: minor bumps may change behaviour).

## Unreleased

### Changed
- `accept` keeps a person's corrected copy protected; `accept --release` hands
  it back to the tool.
- `verify` judges only copies made from the current English: older ones are
  listed as `BEHIND`, smaller differences as `WARN`, and only `BAD` changes the
  exit code. It prints the commands that fix what it found.
- A catalog string kept English after failing the checks is tried once more when
  the model changes.
- With `--stop-after`, a page cut off three times is tried once a day instead of in
  every run, and at once when its English changes.
- A 5xx answer when a run starts exits 4 (unreachable), not 1.
- A hold for more urgent work on the GPU server (`priority_hold`, `model_busy`,
  ...) is waited out within `--stop-after` and then exits 6 (deferred). It used
  to end as exit 4 after three tries, or exit 1 while loading. `single` and `text`
  also exit 6, with one line instead of a traceback, when the card is taken.

### Added
- `--priority 1|2|3` on `run`, `repair` and `single`: overrides the configured
  tier for the lease, the load and every model call of that command.
- `pending`: what waits for translation, why, for how long and what happens
  next, in plain words or as `--json`. `status` now starts with a short summary
  in the same words; its tables are unchanged.
- `keys`: each credential by name and status, never its value, with `--test`.
  `env_files` names files a missing key is read from.
- The verifier also catches English left in a translated page, emptied or cut-off
  paragraphs, repetition loops and model commentary. For copies already on disk
  `verify` prints these as `WARN`, and `pending` lists them as "looks incomplete".
- `run --retry-failed`: also send the catalog strings kept English once more.
- A glossary (`glossary = "..."` in the site config): terms that are never
  translated and terms with one fixed translation per language. Protected before
  the model call, checked after it, and a change re-translates only the pages,
  sections and catalog strings whose copy lacks the term. See `docs/reference.md`.
- `restore`: put back a copy that a run replaced (`--list`, `--stamp`,
  `--dry-run`), with the record of the English it was made from, so an old copy
  is never shown as current. It counts as hand-edited. Catalog language files
  are now backed up too.
- `hold "reason"` / `hold --clear`: a scheduler records why it skips, and
  `pending` shows it.
- An opt-in fallback (`[defaults.away]` or `[sites.<name>.away]`, off by
  default) sends overdue work to an OpenAI-compatible service when the server
  cannot be used, capped per run and with an estimated cost printed.
- `pending` names copies whose English page is gone, and says when no run has
  finished for days.
- HTML comments are never sent to the model and come out byte-identical.

### Fixed
- How long a copy has been behind is counted from when it first fell behind, not
  from the English file's last edit, and covers catalog strings.
- A run cut by its time budget no longer leaves the same pages waiting: oldest
  first, and catalogs left behind go first on the next run.
- A run killed between writing a copy and recording it no longer turns the copy
  into a protected "hand edit".
- A page too long for a timer slot no longer blocks the pages behind it.
- `status` no longer writes the manifest (it holds no lock).
- A key the server refuses stops the run and names the key, instead of failing
  every page; the message no longer names the wrong variable for a cloud backend.
- `status` and `pending` read large catalogs several times faster.
- A server that stops answering no longer counts against every page: the run
  stops after three different pages and exits 4. One page the server cannot
  handle goes last and no longer holds up the others.
- A full or read-only disk gives a plain message and leaves no half-written file.
- A damaged state file is replaced by its previous good copy.
- A half-saved English page, an emptied catalog source or a missing content folder
  can no longer empty or forget translated copies.
- A page or copy that is not valid UTF-8 is left alone and named, instead of ending
  the run or being published with broken characters.
- An English page edited while a run is under way is taken up by the next run, never
  recorded as translated.

## 0.4.0 — 2026-12-02

### Security
- The structure check now fails a translation that has more inline event
  handlers (`onclick=` ...), `javascript:` URLs, `srcdoc` attributes,
  `<iframe>`, `<object>` or `<embed>` than its English source (Markdown passes
  raw HTML through, so the build would otherwise publish them). Content the
  English already has is untouched.

### Fixed (after the first live run of "English leads")
- A page whose only structure problem is a link the English no longer has, sitting in
  the copy's own frontmatter text, fails at once with the field named (`/specialists/...`)
  and "change the link in the copy by hand"; it no longer goes to the fallback model,
  which cannot change that text either.
- A copy's frontmatter text in fields outside `translate_fields` is kept by
  every run (it was replaced by the English page's); an English change to such
  text flags the pair for a person.
- Markdown link addresses are restored, counted and prefixed like `href` ones;
  a copy with an address its English does not have fails (`run`, `verify`).
- `<style>`/`<script>` blocks, fenced code and inline SVG are never sent to the
  model; SVG labels are translated one by one; a differing style/script block
  fails verification.
- Oversized sections are packed by whole blocks (a `<figure><pre>` was cut in
  two). A name the English writes in another spelling is not an injected term.
- Numbers are counted per block (decimals and values of 100 and more); number
  repair works per list item / table row.
- `config` prints `devices` as written.

### Changed
- A part kept from a sibling (its English did not change) is kept exactly as
  it is: it is no longer re-translated because its markup differs from the
  English, and its link targets are no longer rewritten. A page that keeps
  part of its sibling is verified on what the run translated.
- Link targets: order is free; a mangled URL is restored on model output only.
- The "glossary terms used more often" warning is gone (it was noise).
- Locked catalog strings: `hand_prev` survives further English changes; a
  string that fails under `follow_english` keeps the hand text and is not
  re-sent until its English changes again.

### Added
- English leads, part by part. Manifest entries record the English hash of
  every `<h2>` section, every block inside it and every translated frontmatter
  field. A STALE page re-translates only the parts whose English changed and
  keeps the rest byte for byte; a change that needs no model call (a date, a
  non-translated field) is written without the rig. On a real site the
  out-of-date pairs with a baseline needed about an eighth of the English
  characters a whole-page re-translation would send.
- `follow_english = true` / `run --follow-english` (default off): hand-edited
  siblings whose English changed (EDITED+STALE) follow it part by part, keeping
  the hand-corrected parts whose English did not change (`FOLLOW(EDITED+STALE)`;
  pairs that cannot are printed as `HELD`). Hand-locked catalog strings whose
  English changed are re-translated; the hand text stays as `hand_prev`.
- `transforge baseline [--from DIR..] [--untracked-from DIR] [--dry-run]`:
  records baselines without translating (manifest only) — from the current
  English, from the old English found by hash in backup trees, and protected
  `hand` records for UNTRACKED hand-made siblings so they can show as out of date.
- Number check and repair. Numbers are compared by value (decimals such as
  5.9, `128k` = `12万8千`, `49.8M` = `49,8 Mio.`, local digit grouping, no unit
  conversion). A translated block that lost a number gets a fresh request that
  names the numbers, then is translated by its parts; if a number is still
  missing the block's previous text stays and the pair carries `attention`: it
  is never counted as current, is retried three times, then held for a person
  (run exits 1, `status`/`report` name it).
- `transforge repair [--hand] [--dry-run]`: the same repair for pages translated
  earlier, re-translating only the affected blocks or fields.
- `baseline --adopt-updated`, and a content check before any hand record is
  written (the sibling must carry the English's headings, links and code
  spans; missing numbers and date-only evidence are listed).
- `devices = [2, 3]`: placement options tried in order; cards used together
  are written as `[[0, 1]]`.
- Checks: block-level tag counts, Markdown heading count, the word "NSFW" only
  where the English has it, text left in English for Latin-script languages.
  The review stage rejects a correction that drops a number.
- One writing command per site at a time (exit 6 for the second); a sibling
  that changes during a run is not overwritten.
- Failure memory (`<site>-failures.json`): a pair that failed is queued after
  fresh pairs and named in `report` with its run count and reason.
- `status` prints, per language, how many siblings match the current English
  (current + drift + hand-edited), how many are behind, and how many are
  unknown (untracked). `report` counts untracked pairs, pairs behind an English
  change older than 7 days, and no longer says "All translations current" while
  untracked pairs exist.
- `devices = [N]` (defaults or per site): pin every model load to named GPU
  cards (`/load` with `devices`, slots stepping down to fit), so
  translation can share a rig with benchmarks. A lease on other cards no longer
  defers the run; one on a pinned card still does (exit 6). The run leases the
  pinned cards as `transforge-run` and always releases the lease. `status` and
  `config` show the pinned cards.
- One built-in language-name table (adds ko, ru, id, vi, tr, uk); `lang_names`
  in the config only overrides it, and a listed language with no name is a
  config error. Script check for ru/uk (Cyrillic) and a cheap echo guard for the
  Latin-script id, vi and tr (Vietnamese diacritics; Indonesian/Turkish function
  words, applied only when the source is long enough), at both verify call sites.
- String catalogs: YAML/JSON files whose selected strings (JSON Pointers with
  `*`, optional `skip_if`) are translated one by one into `<out>.{lang}.yaml`
  with a per-string source hash, so an unchanged string is never re-sent and a
  changed one is re-translated alone. `lock: true` keeps a hand fix. Listed
  inline (`[[sites.X.catalogs]]`) or in a site-owned TOML file
  (`catalog_index`). `run`/`plan`/`status`/`report` include them; per-string
  verification of placeholders, links, URLs, tags and digits. Placeholders are
  sent as numbered stand-ins (`{0}`) and named again afterwards: Hy-MT2
  translated the names (`{funded}` -> `{Financiado}`) in about 1% of strings
  on a first real run. A string that still fails verification is recorded
  (`failed:`, no text) and not re-sent on every run; a changed English or
  `--force --files` retries it.
- `TRANSFORGE_CONFIG` and `TRANSFORGE_STATE_DIR` override the config file and
  the state directory (scratch runs and tests).

### Fixed
- Windows: paths relative to the site root are kept with `/` everywhere they
  are stored, compared, printed or used as keys. Catalog entries were keyed
  with `\`, so catalogs failed to run or to match `--files`, and
  `run --force --files content/projects/foo.md` selected no job.
- Native Windows has no site lock (no `fcntl`); a writing command now says so
  in one warning line instead of carrying on silently.
- `verify_structure` now counts fenced Markdown block delimiters (bodies only,
  document level — never per chunk, where a block can straddle a boundary).
  A lost fenced block used to pass the gate: a sibling could be written with
  an `OK` line while a fenced block of its English had become unfenced prose. A fence mismatch is a structure problem, so
  it takes the existing one-shot `fallback_model` rung rather than burning
  same-model re-rolls on a deterministic failure.

## 0.3.1 — 2026-11-01

### Added
- `backend = "openai"` (default `"studioforge"`, unchanged): translate through
  any OpenAI-compatible cloud API such as MiniMax. No lease/bench gate, no
  model load, no `priority`/`chat_template_kwargs`; integer `concurrency`
  (`"auto"` = 4); a rig `fallback_model` is ignored (`openai_fallback_model`
  opts in). The rig's key env vars are never sent to the cloud endpoint.
- HTTP 402 (plan window exhausted) stops the run with exit code 8, no retry.

## 0.3.0 — 2026-11-01

### Added
- `transforge init` writes a starter `config.toml` (never overwrites without
  `--force`; `--name/--root/--languages/--endpoint/--model`) (#7).
- `transforge doctor` checks the config, site folders, the state directory, the
  API key source, that the rig answers and offers the configured model. It is
  read-only: no model is loaded and nothing is translated. Exit 0 or 1 (#8).
- `~/.local/state/transforge/transforge.log`: one JSON line per
  run/single/text/accept/warmup/review/init/doctor (command, exit code; no page
  text, no keys), rotated to `.1` at 1 MB (#8).

### Fixed
- `uv.lock` records 0.3.0, so `uv sync --locked` in the container build passes.

### Removed
- **The `X-MCP-Pin` credential** (`STUDIOFORGE_MCP_PIN`, `TRANSFORGE_PIN_ENV_FILE`),
  deprecated in 0.2.0. Both variables are now ignored. The StudioForge API key
  (`TRANSFORGE_LLM_API_KEY`, `STUDIOFORGE_API_KEY`, or `api_key_env` /
  `api_key` in the config) is the only credential; a model load/unload without
  one is refused locally with a message naming it. The compose files no longer
  pass the PIN through.

### Changed
- **Lease check is no longer silently fail-open on a bad 200.** A `/api/leases`
  answer of 200 whose body is not a JSON object with a list under `leases`
  (an HTML page, a JSON error object from a server that is not StudioForge, a
  list or scalar) still reads as "no lease", but now prints one warning per
  process on stderr naming the endpoint. A non-list `leases` value no longer
  raises `TypeError`. 401/403/3xx still fail closed (exit 2); unreachable, 404
  and 5xx are unchanged.
- Docker: the entrypoint refuses to start when the config template is missing
  from the image (exit 1) instead of leaving an empty `config.toml` that was
  never re-seeded; `LLM_BASE_URL` values containing `|`, `&` or `\` no longer
  corrupt the seeded config; the file is written via a temp file and renamed.
- Docker: the compose healthcheck's trade-off is documented in `compose.yml`
  and the entrypoint — "healthy" proves the scheduler loop is alive, not that a
  run is progressing; read the container log for run outcomes.
- `scripts/scrub_check.py`: new `scrub-ok-next` marker suppresses the following
  line (file scan only), for lines that cannot carry a trailing comment such as
  a backslash-continued Dockerfile `LABEL`.
- README: `--no-warmup` is documented accurately (`run` still reads the lease
  list once before the first job; `single`/`text` make no lease check); the
  "two files" sentence describes the program, not the repository.
- `SECURITY.md`: GitHub private vulnerability reporting is the reporting
  channel (the placeholder contact is gone).
- `docs/deploy/docker.md`: no image is published yet; the first `v*` tag
  publishes to GHCR. The Dockerfile's documentation label pointed at `blob/main`
  on a repository whose default branch is `master`.
- `.gitignore`: `.scratch-data/`, `.pytest_cache/`.
- **Licence: MIT No Attribution (MIT-0).** You can use, copy, change and ship
  TransForge with no conditions; no copyright notice has to be kept. You don't
  need to credit this project — but if you do, a link back is appreciated.
  `LICENSE`, `pyproject.toml`, the Docker image label and the README say so.
  Releases up to 0.2.0 were MIT.

## 0.2.0

### Added
- **StudioForge API key.** `Authorization: Bearer <key>` is now sent on every
  StudioForge request (models, status, leases, chat, load, unload). Sources, in
  order: the env var named by `api_key_env`, `TRANSFORGE_LLM_API_KEY`,
  `STUDIOFORGE_API_KEY`, then `api_key` in the config. `transforge config`
  reports where the key came from, never its value. The key is not part of the
  translation config hash (rotating it does not mark pages STALE).
- Contract tests pinning the StudioForge fields TransForge depends on
  (`tests/test_contract_studioforge.py`, fixtures in `tests/contract_studioforge/`).
- Hermetic test suite: a socket guard (`tests/_netguard.py`) refuses any connect
  except to ephemeral loopback ports the tests open themselves; tests talk to an
  in-process fake StudioForge (`tests/_fakesf.py`).
- Windows CI job.
- `SECURITY.md`.

### Changed
- **Lease check fails closed on auth errors.** A 401/403 from `/api/leases` used
  to read as "no lease" (silently disabling benchmark protection); it now stops
  the run with a clear message and exit code 2. An unreachable StudioForge, a
  missing `/api/leases` (404) or a 5xx still read as "no lease" (documented in
  `Rig.leases`).
- Model load/unload no longer requires a PIN when an API key is configured.
- 401/403 responses print a hint naming `TRANSFORGE_LLM_API_KEY` and exit with
  code 2 on every request (not only the lease list); other HTTP refusals keep
  exit code 1.
- `models` and `warmup` report an unreachable StudioForge as `rig unreachable`
  (exit code 4) and a refusal as one line (exit 1/2) instead of a traceback.
- Docker: `TRANSFORGE_LLM_API_KEY` is passed through to the container
  (compose, `.env.example`, docs); the `schedule` service's heartbeat keeps
  ticking during a long translation run, so the healthcheck no longer flips
  to unhealthy while a run takes longer than two minutes.
- README: the install section explains the virtual-environment requirement on
  Debian/Ubuntu (PEP 668) and the Windows equivalent.

### Fixed
- Docker: a rebuild after a source-only change (`transforge.py` / `review.py`
  edited, version unchanged) reused uv's cached wheel from the build-cache
  mount and shipped the previous code. `[tool.uv] cache-keys` now includes the
  two source files and the builder reinstalls the project on every build.
- On Windows, discovered page paths are normalised (`os.path.normpath`), so
  `--files content/projects/foo.md` matches.
- Manifest keys are `/`-separated on every OS. Keys from an earlier Windows run
  (mixed `/` and `\`), backslash keys and `./`-prefixed keys are re-keyed on
  load with their history; they used to read as UNTRACKED, get pruned by the
  next `status`/`plan`/`run`, and the suggested `accept --all` then recorded
  STALE siblings as current.
- The LLM client no longer follows HTTP redirects: urllib re-sent the bearer
  key and the PIN to whatever host a 3xx named. A redirected lease list now
  fails closed (exit 2), like a 401/403.
- `run`: a lease list refused mid-run exits 2 (was 6, "leased"); `--no-warmup`
  reads the lease list before the first job (it used to start a minute of jobs
  unchecked); 401/403 on load-recommended exits 2 with the PIN hint (was 1).
- Docker: the PUID override (`compose.puid.yml`) works for UIDs other than
  1000 (`setpriv --init-groups` needed a passwd entry; `/data` was 0750), and
  a failing manifest scan no longer ends the entrypoint without a message.
- The test suite is platform-aware (path separators, POSIX file modes) and is
  green on Windows (221 pre-existing tests, 11 previously failing).

### Deprecated
- `X-MCP-Pin` on model load/unload (`STUDIOFORGE_MCP_PIN`,
  `TRANSFORGE_PIN_ENV_FILE`). Still sent when available; to be removed in the
  release after 0.2.0. Use the API key instead. A load/unload that rides on
  the PIN alone prints a one-time deprecation warning on stderr.

## 0.1.0
- Initial release.
