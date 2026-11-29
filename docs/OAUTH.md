# Optional OAuth and MCP authentication

MCP is disabled unless exactly one authentication mode is configured. Existing
account/task keys cannot authenticate MCP. The account console remains separate.
No client registration, callback, credential or real recipient is included here.

## Built-in authorization server

Install requirements.txt locally before building. OAuthlib 3.3.1 and its license
are included in the immutable artifact. Configure a private oauth-clients.json
through systemd LoadCredential or ENDNOTE_OAUTH_CLIENTS_FILE:

~~~json
{"clients":[{"client_id":"operator-registered-public-client","redirect_uris":["https://client.example.com/oauth/callback"]}]}
~~~

These are illustrative values, not a configured client. Replace them with the
actual approved public client ID and exact HTTPS redirect. The server implements
preconfigured public clients with token authentication none and S256 PKCE; it does
not implement dynamic client registration or fetching client metadata URLs.

ENDNOTE_PUBLIC_URL must be canonical HTTPS. Route /endnote and the exact metadata
paths to the same service:

~~~text
/.well-known/oauth-protected-resource/endnote/mcp
/.well-known/oauth-authorization-server/endnote
~~~

Existing-account key or email-code login occurs only on the service's own page.
Email-code login sends a real message; it does not create accounts or rotate keys.
Consent selects exact registered runs and read/events scopes. Guest tasks are not
merged by email, and dashboard/task credentials do not grant account login.

Sessions last 15 minutes and use Secure/HttpOnly/SameSite cookies, CSRF and Origin
checks. Codes are single-use with S256 and exact resource/client/redirect binding.
Access tokens last at most 15 minutes; rotating refresh tokens have replay-family
revocation. Consent lasts at most 30 days and refresh cannot extend it. Database
storage contains digests rather than plaintext tokens, codes or account keys.
Owners can inspect and revoke consent in the account console.

Event subscriptions follow durable consent, not an individual access token.
Default TTL is one hour; requested TTL is capped at 24 hours and consent expiry.
A null TTL is finite, not perpetual. Renewal preserves subscription identity;
secret rotation has a bounded overlap. Revocation, client removal, account change,
expiry and unsubscribe stop pending deliveries. This implementation has no replay
cursor. SMTP acceptance, webhook receipt and downstream handling are separate facts.
Local fixture tests do not demonstrate a live external client connection.

## Optional external introspection

Instead of built-in mode, configure a private mcp-auth.json through LoadCredential
or ENDNOTE_MCP_AUTH_FILE. Required fields are resource, issuer,
introspection_endpoint, client_id and client_secret. The resource must equal the
service public URL plus /mcp; issuer and introspection endpoint share an HTTPS
origin. Do not commit populated configuration.

The external authorization server supplies login, consent, code/S256 and token
issuance. Explicit issuer/subject-to-owned-run bindings are made through trusted
local administration with OAuthResource.bind; email matches grant no access.
Every MCP request re-introspects. Local grants/subscriptions are capped at five
minutes. Configuring both modes fails startup.

## Validation and deployment

Use synthetic fixtures and loopback tests before connecting a real client. Verify
exact run/scope isolation, discovery, token renewal/replay, subscription expiry and
revocation independently. External callback challenges and real email tests are
separate from local validation. Follow [deployment instructions](../deploy/README.md)
for checksum-verified activation on an authorized host. No real recovery command
is exposed over MCP; node_adapter.py is fixture-only.
