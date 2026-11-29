# Endnote incident control (local implementation)

Baseline: `929a9e230f5b4e1d0dd0011db2643049f4a39e3e`.
All development and verification use an independent source copy and synthetic fixtures.
No experiment, production service, recipient, callback, secret, or account connection is changed by these checks.

## Run locally

Python 3.10+; install requirements.txt for the optional OAuth implementation. The client and collectors use the standard library. Existing SMTP remains optional.

```powershell
$env:ENDNOTE_STATE_DIR = '.local/control-state'
$env:ENDNOTE_MAIL_ENABLED = 'false'
$env:ENDNOTE_SIGNUP_ENABLED = 'false'
python -m endnote.server --bind 127.0.0.1 --port 8380
```

Open `http://127.0.0.1:8380/endnote/console`. The page starts disconnected and
requires an existing account credential for its own state database. It holds the
credential only in memory; reloading requires reconnecting. A production account
does not implicitly exist in this independent local database. Do not copy production
databases or credentials into this test workspace. To see synthetic data and create
screenshots instead, run the browser verification below; its fixture database is
temporary and deleted afterwards.

The original recipient dashboard remains available and now links to the account
console. Dashboard and unsubscribe tokens never authorize control endpoints.

## Explicit registration and ordered reports

`POST /v1/control/register` requires an account Bearer credential and an owned run.
Body: `run_id`, `project`, optional `manifest` and integer `budget` (default zero).
Registration is explicit, with an immutable manifest. It does not start or change
an experiment. A generation identifies a run incarnation; use a new run for a
new incarnation. Manifest fields: `version`, `generation`, `code_hash`,
`config_hash`, `checkpoint_hash`, `checkpoint_complete`, `process_state`.
Hashes must be 64-character lowercase SHA-256 digests. Partial manifests are
allowed for read-only registration but cannot pass recovery simulation guards.

Registered event reports require integer `generation` and monotonically increasing
`sequence`. The caller persists the sequence and `event_id`; retries reuse both.
Duplicate event IDs are acknowledged. Older sequences are ignored; mismatched
generations and new terminal changes are rejected. Existing unregistered clients
remain compatible. Do not register an already-running reporter until its event
producer can supply these fields; the legacy wrapper does not silently upgrade
or restart it. `Client.register_run` and `Client.report_registered_event` provide
explicit helpers; automatic command execution behavior is unchanged.

## Incidents and independent delivery

`Store.trigger` writes the mail snapshot, incident and matching machine outbox
rows in the same transaction. Queue-full mail snapshots retain the same ID when
promoted from `deferred`. The incident ID is also the mail notice/SMTP Message-ID
and webhook eventId. Payloads contain only a summary with run/generation/project
identifiers; mail body text cannot supply recovery instructions.

Webhook delivery runs in a worker separate from SMTP and outside transactions.
Claims persist a 30-second lease and increment attempts before I/O; after a crash,
expired claims resume with the same event ID. Retries use exponential backoff,
at most eight attempts, capped at one hour. 410/413 and other permanent 4xx
(except 408/429) dead-letter immediately. Access revocation, unsubscribe and
expiration cancel pending deliveries. Dead letters remain reviewable in the console.
Delivery is at least once: callback receipt after a crash can produce a duplicate,
which keeps the same incident ID. There is no claim of exactly-once remote handling.

`mail=sent` means SMTP accepted. `dot=accepted` means webhook received (2xx).
Incident processing remains `awaiting_review`; there is no implemented trusted
dot completion callback, and the UI never claims actual processing is complete.

## MCP Events

OAuth-authenticated JSON-RPC endpoint: `/endnote/mcp`, MCP protocol `2026-07-28`.
Without an explicitly selected OAuth provider configuration this HTTP endpoint
is disabled (503). Account/task management credentials cannot authenticate MCP.
Implements `server/discover`, `events/list`, `events/subscribe`,
`events/unsubscribe`, `tools/list`, and `tools/call`.
The event `experiment.incident` requires an exact `run_id` filter. It covers
failed, heartbeat timeout and runtime timeout triggers. Subscriptions are
persisted, deterministic by principal/callback/name/canonical arguments, and
idempotent. Default TTL is one hour; finite granted TTL is 1 minute–24 hours.
`ttlMs:null` is granted a finite one hour rather than perpetual access.
Replay is not advertised: cursor is null. Events before a verified subscription
or during a subscription gap remain in the incident timeline but are not replayed.

The subscription request must supply the callback URL and `whsec_` secret. There
are no hardcoded callback URLs or generated production secrets. Callback verification
uses a fresh signed challenge and constant-time response comparison. A five-minute
verified cache is scoped to principal, callback, and unchanged secret. Refresh
can rotate secrets with a five-minute dual-signature window. Outbound Standard
Webhooks signatures cover the exact transmitted bytes, stable event ID and fresh
Unix signing time. HTTPS callbacks must resolve entirely to public addresses;
the connection pins the validated IP, keeps the original hostname for TLS/SNI,
and follows no redirects. These checks apply to challenges and every delivery.

Read tools `experiment_status` and `experiment_logs` require an owned registered
run. Logs are supplied as snapshots via an account-authenticated endpoint, capped
at 100 records / 4000 characters each; tool responses are capped at 4000 characters
(default 2000). Known credential, email, URL and private-path patterns are redacted
before storage and again before output. This pattern redaction is not a universal
secret classifier: the producer must avoid reporting sensitive data. No path,
file read, shell, command execution or arbitrary URL-fetch tool is exposed.

`endnote/oauth.py` implements protected resource discovery, WWW-Authenticate
challenges and OAuth token verification via an operator-selected RFC 7662
introspection endpoint. It validates active status, exact issuer/audience,
expiry/nbf, read/events scopes and explicit issuer/subject-to-run mappings.
Even same-owner projects are isolated by those mappings. Every MCP request
re-introspects; raw access tokens are never persisted. Local grants and OAuth
subscriptions are capped at five minutes, bounding the cached revocation window.
Only `endnote:read` and `endnote:events` capabilities are exposed over MCP.

In external introspection mode, login, consent, S256 PKCE and token issuance belong
to the selected external authorization server. Built-in mode is described below.
The remaining provider, client/secret, exact run binding, deployment and routing
steps and their required approvals are specified in [OAUTH.md](OAUTH.md).

Official references checked on 2026-10-03:
- https://developers.openai.com/plugins/build/mcp-events
- https://developers.openai.com/plugins/deploy/connect-chatgpt

After authorized authentication and endpoint setup, inspect discovery/tools with
MCP Inspector; connect via the plugin developer mode or an authorized Secure MCP
Tunnel, refresh metadata, and ask a Work chat/dot to subscribe to one exact
registered run. ChatGPT supplies the callback and secret. Verify a synthetic
event's receipt and separately observe dot handling. This live connection/test,
production release, real notifications and new credentials are not performed here.

## Pause and recovery simulation

`GET /v1/control` or `GET /v1/control/{run}` returns the overview and a credential-
bound, time-limited CSRF token. `GET /v1/control/{run}/pause` is read-only.
`POST /v1/control/{run}/pause` requires account authentication, a matching Origin,
CSRF header and current run/project version. Body: `paused`, `version`, and
`scope` (`run` or `project`). Optimistic version checks reject stale/double actions.
Pausing serializes with the submission decision and blocks actions not yet
committed; it never signals/kills an experiment or changes its reported status.

`Control.plan` / `Control.simulate` are local Python framework APIs, not MCP write
tools. Planning is idempotent by incident/kind/version/manifest. Scientific code
or parameter changes always require human handling. Supported placeholders are
unchanged checkpoint resume and temporary API retry. Simulation validates:

- current control version and incident run generation;
- immutable manifest hash, declared code/config hashes and framework version;
- simulated lock owner/lease and process-absent evidence;
- checkpoint completeness/hash for resume;
- run/project pause and remaining integer action budget;
- confirmed SMTP acceptance and every matching webhook receipt.

Notification failure, deferred mail, missing subscription or unconfirmed receipt
blocks the decision. Concurrent decisions consume the budget once. Unknown
submission results are persisted, cannot be resubmitted or bypassed by replanning,
and need external reconciliation. Pausing after simulation has committed does
not retroactively cancel it. All proof objects in tests are **simulated**; no claim
is made that a real server process or checkpoint was inspected.

Real recovery is unconditionally disabled: no shell/process adapter exists and
there is no environment switch to enable it. `node_adapter.py` now exercises an
adapter contract against its own in-memory `FixtureNode` only, rejecting other
node classes. Synthetic checkpoint/code/config bytes are independently hashed;
durable intents, final fences, one-time budget reservation, lost responses,
coordinator restart and reconciliation are tested. Unknown query responses remain
blocked. This fixture implementation is not evidence of actual server execution.
A future authorized adapter must
verify actual host identity/version, release manifest, distributed lock/lease,
fresh process state, checkpoint bytes, unchanged code/config, budget and pause
at commit time; persist a submission intent before contacting a scheduler; and
reconcile ambiguous outcomes without re-submitting. That integration and approval
are separate remaining work; exact node-side prerequisites are in OAUTH.md.

## Verification

Built-in OAuth provides existing-account login without key rotation, explicit
run/scope consent, OAuthlib-backed code/S256, local tokens and finite durable
consent with refresh rotation/replay revocation. Exact preconfigured public clients
need no external provider. Account-console authorization inspection/revocation
is available. See OAUTH.md for current activation and lifecycle limits;
the previous external introspection mode remains optional and mutually exclusive.

```powershell
$env:ENDNOTE_API_KEY = 'test-only-invalid'
python -m unittest discover -s tests -v
node --test tests/dashboard_ui.cjs
python tests/console_browser.py ../evidence
python tests/oauth_browser.py ../evidence
```

The deliberately invalid environment value prevents legacy client tests from
reading user-private saved credentials. Python backend tests need no network
except local loopback HTTP. Browser verification requires Playwright plus locally
installed Microsoft Edge; it starts a loopback fixture server and substitutes
SMTP/callback transports. All other browser requests are blocked. Screenshots
and `browser-results.json` are emitted to the named evidence directory; no real
experiment data is used.
