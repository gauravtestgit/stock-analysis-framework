# CLAUDE.md

Guidance for working in this repo. It does not repeat the project docs. Read
them directly when you need that context:

- **[README.md](README.md)**: quick start, features, tech stack, DCF settings
- **[ARCHITECTURE.md](ARCHITECTURE.md)**: system design, analysis flow, data models, API reference
- **[DATABASE_SCHEMA.md](DATABASE_SCHEMA.md)**: Postgres tables
- **[SECURITY.md](SECURITY.md)**: security policy and best practices
- **[USER_GUIDE.md](USER_GUIDE.md)**: dashboard usage

Design decisions, known behaviours and parked follow-up work are in
[docs/PROJECT_NOTES.md](docs/PROJECT_NOTES.md), imported here:

@docs/PROJECT_NOTES.md

## Running things (Windows dev box)

- Use the venv interpreter: `./venv/Scripts/python.exe`.
- API: `./venv/Scripts/python.exe run_api.py` (port 8000). Dashboard:
  `./venv/Scripts/python.exe run_dashboard.py`. Restart both after changing
  API routes or dashboard modules.
- Tests are standalone print-based modules. Run them as modules from the repo
  root, with UTF-8 output on Windows:
  `PYTHONIOENCODING=utf-8 ./venv/Scripts/python.exe -m src.share_insights_v1.tests.<name>`
- Streamlit pages can be checked headless with `streamlit.testing.v1.AppTest`.
- Secrets live in `.env` (gitignored; template in `.env.example`). Never commit
  or print it. Production (EC2) has its own Postgres and its own `.env`.

## Working practices

- **One branch per change.** Branch off fresh `origin/main` for each
  independent fix or feature (`fix/...`, `feat/...`, `docs/...`, `chore/...`).
  Don't stack unrelated work onto an open branch.
- Stage files by name; never `git add -A`. The working tree often holds the
  owner's own uncommitted experiments that must not be committed.
- There is no `gh` CLI. After pushing, give the PR link
  `https://github.com/gauravtestgit/stock-analysis-framework/pull/new/<branch>`;
  the owner opens and squash-merges PRs themselves.
- All market data goes through the data provider layer; don't call yfinance
  directly from analyzers or dashboard code.
- Streamlit markdown treats `$` as LaTeX; escape it (`\$`) in prices.

## Gotchas (not written down anywhere else)

- **Two `login_page.py` files, not one.** `dashboard/login_page.py` holds
  `check_authentication()`/`render_navigation()`/`logout()` and is what every
  real dashboard page imports. `dashboard/pages/login_page.py` is the actual
  Streamlit-routed login page (`st.switch_page("pages/login_page.py")`) and
  has its **own separate, diverged** `LoginManager` with slightly different
  demo credentials. Check both before assuming a login change is complete.

- **`test_batch_analysis.py` runs `batch_analysis_service_quant.py`**, not the
  similarly named `batch_analysis_service.py`. The `_quant` version uses
  `ThreadPoolExecutor`. Confirm which service an entry point imports before
  reasoning about batch behaviour.

- **Debug logging is opt-in.** Most per-stock diagnostic output in the
  DCF/calculator/analyzer chain goes through `utils/debug_printer.py`'s
  `debug_print()`, gated by the `DEBUG` env var (default off). Raw `print()`
  calls in analyzer/provider code are mostly in `except` blocks.

- **Dead code:** `src/share_insights_v1/ui_1_0/` is an entire parallel
  Streamlit UI, unreferenced anywhere. Don't edit it thinking it's live.

- **Company type is passed around in three forms**: a plain string (from the
  orchestrator), the `models.company.CompanyType` enum and the
  `config.CompanyType` enum. Compare by `.value`, and look up per-type
  settings with `FinanceConfig.type_adjustments_for()`, never by enum key.

- **No CI, no pytest.** Nothing catches regressions automatically, so
  spot-check changes to shared logic (analyzers, recommendation weighting,
  classifiers) by running the relevant test modules.

- **Dependencies are split across five unpinned requirements files**
  (`requirements.txt`, `requirements-api.txt`, `requirements_dashboard.txt`,
  `requirements_logging.txt`, `api/requirements.txt`). None is authoritative
  or complete on its own.

- **EC2 deployment pulls over plain HTTPS with no stored credential.** The
  repo is public, so read access needs no token. Don't add push-capable
  credentials to the deploy box.

- **`__pycache__`/`.pyc` are gitignored.** Don't recommit compiled bytecode.
