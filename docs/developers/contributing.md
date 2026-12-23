# Contributing

Everything Presence Grid is four subsystems (Python integration, TypeScript/Lit
panel, ESPHome firmware, MkDocs docs) in one repo. Contributing usually means
touching one or two of them. This page covers the shared dev-environment setup,
how to run the tests the pre-push hook enforces, and the PR process.

## Prerequisites

- **Python 3.14.2+** — the setup command below installs the latest stable Home
    Assistant, which needs it. The integration's `requires-python` floor stays
    3.13 for the `2025.2.0` CI job.
- **Node.js 26** and `npm` — for the frontend build and tests. CI uses 26;
    Vitest 5 also accepts 22.12+ and 24, but not 20.
- **CMake** and a C++17 compiler — for the zone engine library tests (only
    needed if you touch firmware).
- **ESPHome CLI** — for firmware compile, if you're building firmware locally.
    Install the version pinned in `firmware/requirements.txt`, for example
    `uv tool install esphome==<that version>`, so local builds match CI/OTA (a
    bare `pip install esphome` floats to latest and can silently change firmware
    metadata between releases). Keep it out of the environment you run the
    integration's tests in: ESPHome and Home Assistant pin different exact
    versions of the libraries they share (`aioesphomeapi`, `pillow`,
    `zeroconf`).
- **`lcov`** (optional) — used by the pre-push hook for C++ coverage on firmware
    changes. `brew install lcov` on macOS. Without it, the hook skips C++
    coverage but still runs C++ tests. (`epp_component_helpers/` is header-only,
    so coverage is implicit in its host tests; lcov only measures
    `epp_zone_engine/`'s `src/`.)
- **`gh`** (optional) — logged in, for `npm run test:select-compat`, which uses
    it to download Home Assistant frontend sources when its cache is missing or
    out of date.

A locally-running Home Assistant is helpful but not required for running the
test suite — the Python tests use a pytest plugin for Home Assistant that
provides fixtures that don't need a real HA instance.

## Clone and set up

```bash
git clone https://github.com/clintongormley/everything-presence-pro-grid
cd everything-presence-pro-grid

# Python environment
python3.14 -m venv .venv
source .venv/bin/activate
python scripts/ci_ha_install.py stable \
    --requirements requirements_test.txt --extra "aioesphomeapi>=29.0.0"

# Frontend dependencies
cd frontend
npm install
cd ..
```

Use a new virtual environment when you move from Home Assistant 2026.10 or older
to 2026.11 or newer. `pytest-homeassistant-custom-component` left installed
beside `pytest-homeassistant` stops pytest before it collects any tests.

For docs work, also install the docs dependencies:

```bash
pip install -r requirements-docs.txt
```

## Install the pre-push hook

The repository ships a pre-push hook at `.githooks/pre-push` that runs format,
lint, tests, and coverage across Python, TypeScript, and C++ before every push.
It's not optional for this project — CI runs the same checks and they need to
pass.

Install it (points `core.hooksPath` at the version-controlled `.githooks/` dir,
so it works in the main checkout and every worktree):

```bash
bash bin/install-hooks.sh
```

## Building the frontend bundle

The HA panel is TypeScript compiled to a single bundled JS file:

```bash
cd frontend
npm run build
```

This produces `custom_components/eppgrid/frontend/eppgrid-panel.js`.

**This bundle is committed to the repository.** Home Assistant serves it as a
static file — there's no build step at HA-install time. That means any frontend
source change must be rebuilt and the resulting `eppgrid-panel.js` committed
alongside the source changes. The pre-push hook runs `npm run build` so the
bundle is always up to date in your commit.

## Running tests

Each layer has its own test command. The pre-push hook runs all of them, but
during development you usually only want the relevant one.

### Python

```bash
pytest tests/ -x -q --cov=custom_components/eppgrid --cov-fail-under=90
```

Run it with the `.venv` active (`source .venv/bin/activate`, or the main
checkout's `.venv` from a worktree), or call `.venv/bin/python -m pytest …`
directly.

- Covers the integration's Python code (device manager, storage, WebSocket API,
    flasher, diagnostics, config flow).
- **Coverage floor: 90%.** The hook fails the push if coverage drops below.
- Uses `pytest-homeassistant` for HA fixtures on HA 2026.11 and newer, and
    `pytest-homeassistant-custom-component` on older HA. Tests import the
    helpers from `tests/ha_harness.py`, which works with either.
- **CI runs the suite against four HA versions** (floor `2025.2.0`, `stable`,
    the newest `beta`, and `dev` from git `main`), and the `nightly.yml`
    workflow re-runs `stable`, `beta` and `dev` daily against the latest
    dependencies. That is what surfaces an upstream release that breaks us —
    *provided the fixtures exercise the upstream behaviour*.
- **`scripts/ci_ha_install.py` installs the `stable`, `beta` and `dev` legs**
    and fails if it does not end up on the HA version it asked for. In
    `tests.yml`, a failed install or a test failure on `beta` or `dev` is only a
    warning, so an unreleased HA cannot block a PR. After a failed install, that
    job skips the steps that need it. In `nightly.yml` both are real failures.
    `stable` and `beta` install Home Assistant with its own
    `package_constraints.txt`, so its indirect dependencies match what users
    run. `aioesphomeapi` still floats to the latest version.
- **When a test depends on a format HA or a bundled library produces, build the
    fixture through that library — never hardcode the string.** Issue #355 (the
    HA 2026.8 ESPHome `unique_id` format change) reached users despite the
    nightly `dev` job because every fixture hardcoded the old
    `{mac}-{type}-{object_id}` form, so upgrading the dependency never fed the
    integration the new format.
    `tests/_esphome_helpers.py:installed_esphome_unique_id()` mints unique_ids
    via the installed `aioesphomeapi` builder at its default version, so the
    format tracks the library (v1 on the floor, v3 on 2026.8+, whatever ships
    next) and `tests/test_esphome_unique_id_installed_format.py` fails on the
    nightly `dev` job if a future format stops normalising. Keep that pattern
    for any device→integration contract.

### Frontend

```bash
cd frontend
npm run test:coverage
```

- Covers components, controllers, and `lib/` modules.
- **Per-file coverage thresholds** (from `frontend/vitest.config.ts`): lines
    90%, branches 85%, functions 90%, statements 90%. Vitest fails the run if
    any file falls below these, which fails the push and CI.
- Layout/geometry assertions (measured sizes, real CSS) need a real browser —
    happy-dom does no layout — so those run separately in headless Chromium via
    `npm run test:browser`.
- A unit test can't prove a dropdown works, because happy-dom has no
    `ha-select`. After changing `src/ui/select.ts`, also run
    `npm run test:select-compat`. Unlike the commands above it is manual, not
    part of the pre-push hook or CI. See `frontend/tools/select-compat/README.md`.

### C++ libraries

There are two host-testable libraries under `firmware/lib/`:

```bash
# Zone engine — the main pipeline (rolling window, perspective, zone state machine)
cd firmware/lib/epp_zone_engine
cmake -B build -S . -DCMAKE_BUILD_TYPE=Coverage -DCMAKE_POLICY_VERSION_MINIMUM=3.5
cmake --build build
ctest --test-dir build --output-on-failure

# Component helpers — small pure helpers extracted from components/epp/
cd ../epp_component_helpers
cmake -B build -S . -DCMAKE_BUILD_TYPE=Coverage -DCMAKE_POLICY_VERSION_MINIMUM=3.5
cmake --build build
ctest --test-dir build --output-on-failure
```

- Only needed if you touch firmware code. The hook runs both when firmware files
    change.
- Coverage floor (hook-enforced): 90% lines on `epp_zone_engine/src/*.cpp`,
    measured with `lcov`. `epp_component_helpers/` is header-only
    (templated/inline) so lcov sees nothing in `src/`; coverage there is
    implicit in its host tests.

### Docs

The docs site builds with MkDocs; `--strict` is required to catch broken links.

```bash
mkdocs build --strict
```

There are no unit tests for docs — `--strict` is the verification.

## What the pre-push hook runs

In order, on every `git push`:

1. **Docs check** — for *structural* changes (file add / rename / delete) under
    the doc-described surface area, **blocks** the push unless
    `docs/developers/architecture.md` or `docs/developers/data-catalog.md` was
    also updated. Pure modifications produce a non-blocking warning. See
    `scripts/check-docs-update.sh`.
1. **Strings check** — if entity files changed with likely user-facing string
    edits, fails if `strings.json` wasn't also updated.
1. **Translations check** — `strings.json` ↔ `translations/en.json` must be
    identical (copy one to the other if you change strings).
1. **Python environment** — picks the Python for the three Python steps below:
    the checkout's own `.venv` from [Clone and set up](#clone-and-set-up), else
    the main checkout's (a worktree without its own `.venv` uses that one),
    else the first `python3` on your `PATH` when no `.venv` exists. If the
    chosen Python can't import `aioesphomeapi`, this step fails, without trying
    the next one, and the format, lint and test steps are skipped. See
    `scripts/hook-python.sh`.
1. **Python format** — `ruff format --check`.
1. **Python lint** — `ruff check`.
1. **Python tests + coverage** — `pytest` with 90% floor.
1. **C++ build / tests / coverage** (only if firmware code changed) — CMake +
    CTest + `lcov` with 90% floor.
1. **TypeScript format** — Biome.
1. **TypeScript lint** — Biome.
1. **TypeScript build** — Rollup, which produces the committed bundle.
1. **TypeScript tests + coverage** — Vitest.

If any step fails, the push aborts. Fix the issue, re-stage, and push again.

!!! tip

    Running the hook locally via `./.githooks/pre-push origin main` is a faster way
    to catch failures than waiting for a rejected push.

## PR process

1. Work on a feature branch cut off `main`.
1. Make small, focused commits — one concern per commit. See
    [commit style](#commit-message-style) below.
1. Add user-facing changes under `## Unreleased` in `CHANGES.md`, creating the
    heading if it is missing. A final release uses that section for the release
    notes unless a `## v<version>` section already exists, and `bin/release.sh`
    stops if the section it would use is missing or has no entries.
1. When ready, open a PR against `main`.
1. CI runs the same checks as the pre-push hook, plus the firmware-compile
    matrix and HACS / Hassfest / CodeQL. Most jobs are **path-gated** via
    `.github/filters.yml`: a `changes` job in each workflow classifies the
    diff, and a job whose paths didn't change is *skipped*. Because a skipped
    required check satisfies the branch ruleset, a doc-only PR (or the
    automated `manifest.json` version bump) goes green running only the jobs
    its files can affect — the heavy Python / Frontend / C++ test work does not
    run for a change that can't touch it. Editing a workflow or `filters.yml`
    re-runs the full suite it governs. Two constraints the ruleset imposes:
    - Do **not** convert the gating to workflow-level `paths:` filters: a
        required check that never posts leaves the PR blocked forever, which is
        why the gating is per-job with `if:` instead.
    - The **Python and CodeQL matrix jobs gate at the *step* level**, not the
        job. A job-level `if:` skip fires before the matrix expands, so the
        required `Python (HA …)` / `analyze (…)` contexts never post and the PR
        blocks; step-gating keeps the matrix (and its contexts) intact while the
        real work still skips.
    - **CodeQL is gated like everything else** — it no-ops on a doc-only or
        version-bump PR. This is only safe because the ruleset's code-scanning
        merge rule was removed; CodeQL findings are now advisory (Security tab),
        not a merge gate. The `analyze (…)` status checks stay required, so
        CodeQL still runs on any PR that touches source.
1. Respond to review comments inline. The repo uses **regular merge commits**
    (not squash) as its merge strategy — keep your history clean before
    requesting merge.
1. Once approved and green, merge via the GitHub UI ("Create a merge commit").

## Commit-message style

Observed convention from `git log`: `type: summary` where `type` is one of
`docs`, `feat`, `fix`, `chore`, `test`, `refactor`. Keep the subject under ~70
characters; expand in the body when the "why" isn't obvious from the diff.

Examples from this repo's history:

- `feat: automate firmware publishing on release`
- `fix: detect device going offline during OTA from device list`
- `docs: write Firmware page`
- `chore: drop committed fw/ — Pages stages from latest release`

## What not to commit

`.gitignore` already excludes the usual suspects (`.venv/`, `__pycache__/`,
`node_modules/`, `dist/`, `site/`), plus planning artefacts under
`docs/superpowers/`. If you've added a `docs/superpowers/` spec or plan while
designing your change, leave it local — it won't be committed or pushed.
