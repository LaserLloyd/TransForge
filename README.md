# TransForge

TransForge keeps a static website translated into many languages, using a translation model that you run yourself.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/readme/cli-status-plan.png" alt="transforge status, plan and config for a small example site: one sibling current, one stale, the rest missing, with the counts of siblings that match and are behind the English"><br><sub><code>status</code> and <code>plan</code> show which language siblings are current, stale or missing, decided by content hash rather than file times.</sub></td>
    <td width="50%"><img src="docs/screenshots/readme/cli-help.png" alt="transforge --help listing status, plan, run, repair, single, text, accept, verify, baseline, warmup, models, report, config, init, doctor and review, with auth, exit codes and backends"><br><sub>The full command set, config locations, auth and exit codes in <code>transforge --help</code>.</sub></td>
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

**Additionally:**
- Plain files in your site tree: `page.md` gets `page.ja.md` beside it ([naming](docs/reference.md))
- Built-in names for 15 languages; you list the languages per site
- YAML and JSON string catalogs, not only pages ([reference](docs/reference.md))
- Works with a StudioForge or llama.cpp server, or an OpenAI-compatible API
- Can pin the model to one GPU and takes a lease before using it ([reference](docs/reference.md))
- Optional second pass that corrects only the top of each page with an API of your choice ([reference](docs/reference.md))
- Offline `status`, `plan` and `--dry-run` that make no model call
- Exit codes that say "try again later" apart from "something is wrong" ([reference](docs/reference.md))

## Quick start

You need a model server that speaks the OpenAI-style `/v1` API (for example a StudioForge or llama.cpp server). Python 3.11 or newer; `uv` fetches one if needed.

```bash
uv tool install git+https://github.com/LaserLloyd/TransForge   # scrub-ok: public repo URL
transforge init                  # writes ~/.config/transforge/config.toml
$EDITOR ~/.config/transforge/config.toml   # set endpoint, model, and your site's root and languages
export TRANSFORGE_LLM_API_KEY=...          # only if your server wants a key
transforge doctor                # checks the config and the server
transforge status --all          # offline: which siblings are missing or stale
transforge pending               # what waits, why, and what happens next
transforge keys --test           # are the keys there and accepted
transforge run --site example --dry-run    # lists what would be sent, calls nothing
transforge run --site example    # translates and verifies
```

You should see each page listed as current, stale or missing, then the new `*.ja.md`-style files next to your English pages. Other install paths (pipx, venv, Docker, Windows, macOS): [docs/install.md](docs/install.md).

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
