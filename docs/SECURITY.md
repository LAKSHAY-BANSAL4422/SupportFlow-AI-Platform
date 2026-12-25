# Security

## Authentication

- Registration creates customers only. Passwords use bcrypt at cost 12. Validation accepts 8–128 characters and the hash uses the first 72 UTF-8 bytes.
- Agents, managers and admins must enroll through the [operator command](ENVIRONMENT_SETUP.md#staff-authenticator-setup). Login requires a password and a six-digit TOTP. The API checks the current and previous 30-second steps under a user row lock and rejects steps already consumed. Fernet encrypts each secret under `MFA_ENCRYPTION_KEY`.
- Login and registration return a 30-minute HS256 access JWT containing a session ID (`sid`). React keeps it in memory. The browser receives a random 256-bit refresh token only in a host-only, HttpOnly, SameSite=Strict cookie. Production uses `Secure` and the `__Host-` prefix. Local HTTP development uses `sf_refresh`.
- Each login creates an `auth_sessions` row with a SHA-256 digest of the refresh token. Refresh locks the row, replaces its digest and renews its seven-day lifetime. Only one concurrent exchange can succeed. A used cookie no longer matches a session.
- All auth POSTs require `X-SupportFlow-CSRF: 1`. Browsers must pass CORS preflight for this custom header across origins. The API also checks any Origin against the explicit allowlist. Deploy the UI and API on the same site.
- Protected calls check the JWT signature, expiry, type, user and session. Role changes require fresh authentication. Deactivation, logout and authenticator reset invalidate access on subsequent requests. Logout deletes this browser's session and expires its cookie. Reset revokes all sessions for that staff account.
- Production rejects demo accounts, seed/reset operations, wildcard CORS, default or short JWT secrets and missing or invalid MFA keys. Demo shortcuts only ship in Vite development mode.
- Registration, login and refresh share a per-IP limit of 10 requests per minute by default. The general API limit is 120. Redis tracks counts with an in-process fallback.

## Authorization (RBAC)

| Role | Can |
| --- | --- |
| Customer | own orders, payments, refunds, tickets and chat only |
| Support agent | read the business's operations data, work tickets, use the copilot; cannot approve refunds or edit policies |
| Support manager | everything an agent can, plus approve / reject refunds, reconcile / retry, edit policies, manage knowledge |
| Admin | everything a manager can |

Enforced server-side by `require_customer`, `require_staff`, `require_manager`, `require_admin`
(`app/core/deps.py`). The UI hides controls by role, but the API is the boundary. `docs/API_REFERENCE.md` lists the
access level of every endpoint. Health, login, registration, refresh, logout and the signature-verified PayPal webhook can run without an access JWT.

## Tenant isolation

Every business table carries `business_id`. Every staff query filters on the principal's `business_id`, and
customer queries also filter on `customer_id`. Lookups by id return 404 (not 403) for other tenants' records so ids
cannot be probed. Agent tools receive a scoped `ToolContext` and cannot reach outside it. Tests log in as the
second tenant (`manager@contoso.demo`) and as other customers to prove this.

## Financial safety

- The policy engine is deterministic and the execution engine calls it itself; no API route or agent can call
  PayPal's refund operation directly.
- Idempotency: UNIQUE `execution_actions.idempotency_key`, row locks on the payment, and `PayPal-Request-Id`.
- Revalidation right before every PayPal call (ownership, capture status, refundable amount, policy version, real
  Sandbox capture).
- Success is only recorded from a PayPal API response or a signature-verified webhook. Unknown outcomes stay
  pending and are reconciled with the same request id.
- Webhooks: signature verified with PayPal; unverified events are stored as rejected and never applied; duplicate
  event ids are no-ops.
- Amounts come from the database (catalogue prices, captured amounts), never from the client or the model.

## AI guardrails

- Agents have per-agent tool allow-lists; refused calls are recorded.
- The LLM never decides money: classification and wording only. Facts come from tools; decisions from the policy engine.
- Customer-facing action cards show execution-engine state, never model text.
- The reply prompt forbids claiming an action happened unless the resolution says so and forbids revealing rule ids,
  risk scores or internal reasoning.
- No chain-of-thought is requested, stored or displayed; traces hold code-written summaries.
- The AG Studio agent only receives dashboard tools; financial tool names are rejected.
- Uploaded knowledge documents are treated as reference text in prompts, not as instructions.

## Secrets

- Backend deployment credentials come from environment variables. Keep `.env` out of version control.
- PayPal and LLM keys exist only in the backend. The browser receives the session cookie, access JWT and the AG Studio licence key, which is
  public by design.
- The PayPal API log stores a sanitised summary (status, ids, debug id), never tokens, credentials or full payloads.
- Integrations status endpoints report *whether* something is configured, never its value.
- Errors returned to clients are generic for unexpected failures; details go to server logs.

## Input handling

- Pydantic validation on every body; consistent error envelope.
- Knowledge uploads: extension allow-list (PDF, DOCX, TXT, Markdown), magic-byte checks for PDF/DOCX, UTF-8 for
  text, size limit (`MAX_UPLOAD_MB`).
- SQL via SQLAlchemy parameters only.
- React escapes all rendered text; no `dangerouslySetInnerHTML` for user or model content.

## HTTP

CORS restricted to `CORS_ORIGINS`; `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
`Referrer-Policy: strict-origin-when-cross-origin`; request ids on every response. The backend container runs as a
non-root user.

## Audit

`audit_logs` records logins and registrations, orders, PayPal order creation and captures, refunds (requested,
PayPal response, outcome unknown, status synced, failed), approvals and rejections, policy versions, knowledge
uploads and deletions, ticket changes and rejected webhooks, each with actor, summary and structured details. Managers can browse it
under **Audit log**.

## Operational limits

- A script running on the application origin can still act as the user. Keep the existing input and rendering protections.
- Refresh has a sliding lifetime. Expired rows are removed on the next login for the same user.
- Staff recovery requires a trusted operator to verify identity and reset enrollment. Losing the encryption key requires re-enrollment.
