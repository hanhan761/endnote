# Local verification

Run from a clean public-source checkout:

~~~sh
python -m pip install -r requirements.txt
python scripts/package_release.py
python -m unittest discover -s tests -v
node --test tests/dashboard_ui.cjs
~~~

Backend tests use temporary databases, synthetic addresses and injected mail/
callback transports. HTTP checks use loopback. The release validator checks
bounded archive members and per-file checksums, including the dependency license.
No host connection, production deployment, live experiment, email delivery or
external MCP subscription is implied by passing these checks.

Optional browser checks require Playwright and Microsoft Edge:

~~~sh
python tests/console_browser.py .local/evidence/console
python tests/oauth_browser.py .local/evidence/oauth
node tests/dashboard_progress_browser.cjs .local/evidence/progress
~~~

Keep evidence, screenshots, logs, build dependencies, private configs and runtime
state out of Git. Historical operator-specific deployment receipts and one-off
patch scripts are intentionally excluded from the public tree.

## Public-source validation (2026-11-29)

- 187 Python unit tests passed, including the built release manifest.
- 41 dashboard DOM/interaction tests passed.
- Headless browser fixtures: 15 console checks and 13 OAuth checks passed.
- Progress bars matched reported proportions at 1400, 768 and 390 px under the production CSP.
- A synthetic scheduler probe verified current-user scoping and optional partition selection without SSH.
- Staged source objects were checked for personal paths, non-example addresses and credential patterns; no findings remained.

These are local synthetic checks, not production activation or live external integration results.
