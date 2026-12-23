# TransForge

TransForge keeps a static website translated into many languages, using a translation model that you run yourself. It is a command-line tool for a person or small team who keep their site as Markdown pages (and YAML or JSON string files) and want every language to follow the English. You run it by hand or on a timer; it writes `about.ja.md` beside `about.md` and leaves the building of the site to you.

[Try it in five minutes](#try-it-in-five-minutes).

<table>
  <tr>
    <td><img src="docs/screenshots/readme/cli-pending.png" alt="transforge pending for a small example site: a hold with its reason, one hand-edited page that needs a person with the command to run, and three items the next run will translate"><br><sub><code>pending</code> says what is waiting, why, and what happens next.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/readme/cli-status-plan.png" alt="transforge status, plan and config for a small example site: a summary first, then one copy current, one stale and the rest missing, then the jobs a run would do and the resolved settings"><br><sub><code>status</code> and <code>plan</code> show which copies are current, stale or missing, decided by content hash rather than file times.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/readme/cli-help.png" alt="the command list from transforge --help: status, pending, keys, restore, hold, plan, run, single, text, repair, baseline, accept, verify, warmup, models, report and config"><br><sub>The command list from <code>transforge --help</code>.</sub></td>
  </tr>
</table>

## Why TransForge

- Your pages stay on your own server. An OpenAI-compatible cloud API is an opt-in backend, not the default.
- After you edit an English page, only the parts you changed are translated again, so a small edit is a small job.
- Corrections that a person made to a translation are kept.
- A doubtful translation is flagged for a person instead of being published as if it were fine.

## Features

**Re-translates only what changed.** Every translated page records which English text each section, block and field came from. When the English changes, only those parts are sent to the model. Staleness is decided by content hash, never by file times.

**Keeps hand corrections.** A copy a person edited is never overwritten without `--force`. Text in the copy whose English did not change stays exactly as it is, markup included.

**Checks the result before it counts.** Output is verified structurally: headings, code, links, images, numbers, and scripts or inline handlers that the English does not have. A page that fails is flagged (`ATTN`, or `HELD` after repeated tries) and is never reported as current. Writes are atomic.

**Lets you go back.** A copy is backed up before a run replaces it, and `restore` puts it back.

**Says why nothing is happening.** `pending` shows what waits and why, including a reason your scheduler recorded with `hold` when it skips a run.

**Has a fallback you can switch on.** An `[away]` table can send overdue work to an OpenAI-compatible service when your server cannot be used. It is off unless you turn it on ([reference](docs/reference.md#the-away-fallback)).

**Additionally:**
- Plain files in your site tree: `page.md` gets `page.ja.md` beside it ([naming](docs/reference.md))
- Built-in names for 15 languages; you list the languages per site
- YAML and JSON string catalogs, not only pages ([reference](docs/reference.md))
- Works with a StudioForge server, or with an OpenAI-compatible `/v1` API (`backend = "openai"`)
- Can pin the model to one GPU and takes a lease before using it ([reference](docs/reference.md))
- Optional second pass that corrects only the top of each page with an API of your choice ([reference](docs/reference.md))
- Offline `status`, `plan` and `--dry-run` that make no model call
- Exit codes that say "try again later" apart from "something is wrong" ([reference](docs/reference.md))

## Try it in five minutes

You need a model server with an OpenAI-style `/v1` API. Python 3.11 or newer; `uv` fetches one if needed. The commands below are for a POSIX shell; other install paths (pipx, venv, Docker, Windows, macOS) are in [docs/install.md](docs/install.md).

**1. Install.**

```bash
uv tool install git+https://github.com/LaserLloyd/TransForge   # scrub-ok: public repo URL
```

**2. Make two sample pages** (or skip this and use your own site).

```bash
mkdir -p ~/sites/example/content/pages ~/sites/example/content/projects
cat > ~/sites/example/content/pages/visit.md <<'EOF'
---
title: Visit us
excerpt: Opening times and the way in.
---

## When to come

The gate is open from 9 to 12 every Saturday. Bring gloves and a bottle of water. Use
the side entrance next to the bus stop, and close it behind you so the hens stay in.
EOF
cat > ~/sites/example/content/projects/rain-barrel.md <<'EOF'
---
title: The rain barrel
excerpt: Collecting water from the shed roof.
---

## What you need

One barrel of 200 litres, a short pipe and two bricks to lift it off the ground.

## Looking after it

Clean the screen once a month and empty the barrel before the first frost.
EOF
```

**3. Write the config.** Use your server's address and a model it serves.

```bash
transforge init --name example --root '~/sites/example' --languages ja,de \
  --endpoint http://localhost:1234 --model publisher/repo/file-stem
transforge models          # lists what the server offers, if the model name was a guess
```

The default backend is [StudioForge](docs/reference.md#warmup-concurrency-leases). For any other server (llama.cpp's own server, for example), add `backend = "openai"` under `[defaults]` in `~/.config/transforge/config.toml`. If that server wants a key, also add `api_key_env = "NAME_OF_YOUR_VARIABLE"`.

**4. Check, look, then translate.**

```bash
export TRANSFORGE_LLM_API_KEY=...          # only if a StudioForge server wants a key
transforge doctor                          # checks the config and the server
transforge status --all                    # offline; exit code 1 means work is waiting
transforge run --site example --dry-run    # lists what would be sent, calls nothing
transforge run --site example              # translates and verifies
transforge pending                         # what still waits, and why
```

`run` prints `OK` for each page and language, and the new `visit.ja.md`, `visit.de.md` and so on appear next to the English pages.

## Where keys go

A key is read from an environment variable. For a StudioForge server that is `TRANSFORGE_LLM_API_KEY` (or `STUDIOFORGE_API_KEY`); for `backend = "openai"` it is the variable named in `api_key_env`. A timer has its own environment, so the key has to be set there too, or listed as a file of `NAME=value` lines in `env_files`.

```bash
transforge keys            # each key by name, where it was read from, present or missing
transforge keys --test     # asks each service whether it accepts the key
```

A key's value is never printed. Details: [Keys](docs/reference.md#keys).

## Backup and restore

Every copy a run replaces is kept in `~/.local/state/transforge/backups/<site>/<date-time>/`.

```bash
transforge restore --list
transforge restore --files content/pages/visit.md --langs de --dry-run
transforge restore --files content/pages/visit.md --langs de
```

A restored copy counts as hand-edited, so its text is protected. The record of which English it was made from goes back with it: if the English has changed since, `restore` says so and `pending` lists the copy as behind. To keep it exactly as it is, use `transforge accept --files content/pages/visit.md --langs de`; to translate it again, use `transforge run --force` with the same options. The state folder holds the record of what each copy was made from, so include it in your own backups together with your site.

## When something goes wrong

Start with `transforge pending`.

| What you see | What to do |
|---|---|
| `rig unreachable`, or "the model server stopped answering" (exit 4) | Start or check the server. Nothing is counted against the pages; run again. |
| `rig returned HTTP 404 ... /api/status` | The server is not StudioForge: set `backend = "openai"`. |
| A line naming a key, exit 2 | `transforge keys --test`, then set the key it names. |
| Exit 6 | Nothing is broken: the GPU is leased, another run is working, or pages are waiting for the reason in the `HELD` lines. Run again later. |
| "the disk is full" or "read-only" (exit 1) | Make room, then run again. |
| "content folder missing" (exit 2) | The site is moved or half-built. Restore the folder or fix `content_dirs`. |
| `HELD ... half-written` | Finish saving the English page; the next run takes it. |
| `BAD` from `verify` | Run the `fix:` command it prints, after reading the page. |
| A translation got worse | `transforge restore` |

## Limits

- It translates Markdown pages and YAML or JSON string files from English. It does not build your site, and it does not read text inside images.
- Folders in `content_dirs` are not searched recursively.
- The checks are about structure, numbers and obvious failures. They cannot tell you a translation reads well; have a speaker of the language look at what matters.
- A translated page shorter than 200 characters is refused as suspiciously small, even when the English page is short too.
- The `[away]` fallback takes over only when the server cannot be used at the start of a run, not when it stops answering halfway.
- On native Windows there is no lock, so do not run two commands on one site at the same time.

## Requirements

- Python 3.11 or newer and PyYAML (installed for you by `uv tool install`)
- A model server reachable over HTTP. TransForge opens no port of its own.

## Documentation

| Topic | Where |
|---|---|
| Install on Linux, macOS, Windows, Docker; first run; upgrade | [docs/install.md](docs/install.md) |
| Config, manifest model, commands, leases, verification, catalogs, exit codes, review stage | [docs/reference.md](docs/reference.md) |
| Docker deployment | [docs/deploy/docker.md](docs/deploy/docker.md) |
| Tests and privacy checks | [docs/development.md](docs/development.md) |
| Security policy | [SECURITY.md](SECURITY.md) |
| Changelog (current version 0.4.0) | [CHANGELOG.md](CHANGELOG.md) |

## How it compares

As of December 2026, checked against each product's own documentation.

| | TransForge | DeepL API | Weblate | Crowdin | [Co-op Translator](https://github.com/Azure/co-op-translator) |
|---|---|---|---|---|---|
| Where it runs | Your machine, calling a model server you run | DeepL's hosted endpoints | Self-hosted (Docker, packages, Kubernetes, source) | Crowdin's own platform, on AWS data centers | Your machine or GitHub Actions, calling a model service |
| Translation engine | Your local model; OpenAI-compatible API opt-in | DeepL's own | Connects to DeepL, Google Cloud Translation, Azure, and LLM services including OpenAI-compatible ones | An AI provider you choose (OpenAI, Anthropic, Azure AI or another), your own model keys, or one of 40+ machine translation engines | Azure OpenAI, OpenAI or Anthropic |
| What it handles | Markdown pages and YAML/JSON catalogs in a site tree | Text and whole documents | Many file formats, including Markdown, MDX and HTML | Many file formats, Markdown documentation included | Markdown and Jupyter notebooks; text inside images with Azure AI Vision |
| Setup | One config file, one command line tool | An API key and your own code | A server to install and run | An account synced with your GitHub repository; translations come back as a pull request | A pip package, a model API key and one command line tool |
| After the source text changes | Re-translates only the changed sections, blocks and fields; hand corrections stay | Not found in the pages we read | Marks the translation of a changed string as needing a rewrite | For each changed string you choose to keep its translations, or they are deleted | Finds stale files and, by default, retranslates the whole changed file |
| Checks on the result | Headings, code, links, images and numbers; a page that fails is flagged and never called current | Not found in the pages we read | Quality checks on each string | QA checks, such as tags, placeholders and numbers | `co-op-review` checks structure, code literals and local links |

DeepL is the better choice when you want its translation quality with no server of your own. Weblate is the better choice when several people translate and review in a shared web interface. Crowdin is the better choice when you want a localization platform that is run for you and synced with your GitHub repository. TransForge fits when one person or team owns the site files and wants a local model to keep every language in step.

Co-op Translator does a similar job from the command line or GitHub Actions, and is the better choice when Azure OpenAI, OpenAI or Anthropic is the model you use.

## License and contact

MIT No Attribution ([MIT-0](LICENSE)). Releases up to 0.2.0 were MIT. Changes are listed in [CHANGELOG.md](CHANGELOG.md). Issues and pull requests go to the GitHub repository.

## Recent updates

- **2026-12-24 (on `dev`, after 0.4.0):** `run`, `repair` and `single` take `--priority 1|2|3`, so an urgent translation can go ahead of background work on a shared GPU server. When the server is busy with something more urgent, a run now waits and, if its time runs out, is put off for the next slot instead of being reported as "rig unreachable".
- **2026-12-23 (on `dev`, after 0.4.0):** You can put back a translation that a run replaced with `restore`, and `pending` now says what is waiting, why, and what happens next. One page the server cannot handle, a full disk or a half-saved file no longer stops or damages the rest, and a run never reports work as finished while something is still held back.

Older changes: [CHANGELOG.md](CHANGELOG.md).
