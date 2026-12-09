# Aligning the desktop app and email invites with `main`

Branch: `feature/desktop-alignment`, based on `main` at `ba1b5c4` ("feat: add agents and upload resume feature (#34)").

#15 (the recruiter desktop app and email screening invites) merged before #18 to #34 landed. This branch checks that everything #15 built still holds on top of the newer work, and makes the desktop app use the backend features that arrived since. It also fixes three bugs found on the way.

## 1. What was checked

| #15 feature | Newer change it meets | Result |
| --- | --- | --- |
| Email invite workflow (`send_invite`, `call_joined`, expiry and reminders) | #34 adds resume workflows to the same worker | Unchanged since merge; all 8 workflow tests pass (5 screening, 3 resume) |
| Join page and old-link forwarding (`public_invites.py`, `join.html`, `invites.py`) | none | Unchanged since merge |
| Starting a screening (`screenings.py`) | #34 requires an extracted resume; the assistant can also start screenings | Shared `start_screening_for`; a 409 now also means "no resume yet" (the app is fixed for this, see §3) |
| Voice agent in email mode | #23/#33 fetch per-job provider keys from `/internal/calls/{id}/providers`, only for live calls | A joined email call is `in_progress`, which counts as live, so the agent gets its keys |
| `GET /me` | #14/#18 add `account_id` to each membership | Used by the new Team screen |
| Keycloak sign-in for the app | Compose pins the issuer to `http://localhost:8080` | The app defaults to it; no `/etc/hosts` entry needed |
| Migration `0003_call_invites` | renumbered to `0004` on merge | Old local databases at our `0003` must be recreated (see the checklist) |

## 2. Desktop app: new screens and actions

| Screen | What it adds | API |
| --- | --- | --- |
| **Team** (Account → Team; owners and admins only) | Invite someone with a role per tenant; see everyone's access; edit a person's roles; remove someone's access. Tenants you don't administer are shown read-only, and you can't remove yourself. | `POST /accounts/{id}/invitations`, `GET …/members`, `PATCH …/members/{user_id}`, `DELETE …/members/{user_id}` |
| **Secrets → Replace** | Rotate a key's value or rename it. The secret keeps its id, so every provider slot using it switches immediately. | `PUT /accounts/{id}/secrets/{secret_id}` |
| **Application → Other jobs** | Add the same candidate to another job; their resume is reused and scored for it. | `POST /tenants/{org}/applications` |
| **Application → Screening** | Shows the server's reason when a screening can't start (no extracted resume, or already running) instead of always saying "already in progress". The help text explains reminders and old links. | `POST …/screenings` |
| Bridge | `PATCH` is supported end to end. `api()` previously sent any unrecognised method as a `POST`; it now rejects unknown methods. | `main.js`, `preload.js` |

Coverage: every recruiter-facing endpoint on `main` is now used by the app. These are deliberately not in the desktop app:

- `POST /platform/break-glass`, an operator tool for platform admins, who have no tenant membership to browse with.
- `POST /tenants/{org}/mcp`, for MCP clients rather than people.
- `POST /tenants/{org}/calls`, a dev-only route.

## 3. Bugs fixed

| # | Bug | Impact | Fix |
| --- | --- | --- | --- |
| 1 | **Creating a tenant made it unreachable.** `POST /accounts/{id}/tenants` created the organization without a membership for the owner, and tenant access comes only from memberships. | The owner got 404 on the new tenant, it never appeared in `/me` or the switcher, and the app said "X is ready" while staying put. | The creating owner gets an `owner` membership, as signup's `found_organization` already does. |
| 2 | **The members list leaked other accounts' memberships.** Each member's memberships were returned from every account they belong to. | An admin of one company saw which organizations someone belongs to at another company. Sending a member's memberships back in a `PATCH` failed with 403 for anyone in two accounts. | Memberships are scoped to the account. Each also carries `org_name`, an additive field. |
| 3 | **`make dev` could not invite the dev users.** `grant_membership --role owner` created the tenant role but no `account_owners` row. | Since #18, the dev owner was not an account owner: every account API call returned 404, and recruiter/viewer were never invited. `make dev` printed "failed to invite". | The script records account ownership when granting `owner`. |
| 4 | **The app showed the wrong reason when a screening was refused.** | "Already in progress" was shown when the real reason was a missing resume. | The app shows the server's message and refreshes. |
| 6 | **`LLM_BASE_URL` leaked into speech-to-text and the agent's voice.** Provider resolution applied the env gateway URL to every slot. | With an OpenAI-compatible gateway (e.g. OpenRouter), Deepgram was pointed at the gateway and returned 404. The agent greeted the candidate, then the session closed: every voice call failed and was re-invited. | Anupam's fix `b673208` from the unmerged `fix-llm-base-url-leaking-into-stt` branch, applied here unchanged, with its test. Whichever lands first, the other drops it. |
| 7 | **The agent never left the room after its goodbye.** In livekit-agents 1.x, returning from the entrypoint does not disconnect the job. | The call was recorded as completed, but the candidate's join page stayed on "Connected" in silence, because it waits for the agent to leave before showing "you're all done". Web-mode calls had the same gap. | The agent shuts its job down right after reporting the outcome, on both exit paths. |
| 8 | **`make k3d-up` deadlocked on a fresh cluster.** It waited for OPA to be ready before migrating, but OPA becomes ready only after loading its bundle, which the API builds from tables that exist only after migrating. | The bundle endpoint returned 500, OPA never became ready, and the script timed out. The edge could not be brought up from scratch. | Wait for the API, migrate, then wait for OPA. |
| 9 | **`make k3d-up` could silently ship a cluster without the app images.** On Docker's containerd image store, importing all images in one batch fails ("content digest … not found") while k3d still prints "Successfully imported". | `aihr-api` and `temporal-worker` sat in `ImagePullBackOff` (pulling `aihr-api:local` from Docker Hub). | Import images one at a time, and fail loudly if the two app images aren't in the cluster. |
| 10 | **The gateway asked OPA before verifying the JWT.** Envoy Gateway's default filter chain runs `ext_authz` before `jwt_authn`, so OPA never saw `x-jwt-sub`. | Every request through the gateway was denied with 403: signed-in users, the owner's own invitations, and requests with no token (which should get 401). The edge design in `deploy/README.md` could not work. `k3d-verify`: 4/15. | An `EnvoyProxy` (`aihr-proxy`) that orders `ext_authz` after `jwt_authn`, attached to the Gateway. `k3d-verify` now passes, apart from one expectation that was wrong (below). |
| 11 | **Invite links crashed (500) on a server without an invite key.** | On k3d, `/public/invites/…` returned 500 instead of a clear answer. | Missing configuration is now `InvitesNotConfigured` (a `RuntimeError`) and the endpoints answer 503, as starting a screening already does. k3d's config now sets a local key and `PUBLIC_BASE_URL`. |
| 12 | **`k3d-verify` expected 404 when a recruiter opens break-glass.** | With OPA enforcing correctly, the edge answers 403 (as the README's "two layers answer differently" says); 404 is the API's answer, which the gateway never reaches. | The expectation is now 403. Note: the script opens a 60-minute break-glass scope, so a second run within the hour sees "platform admin without break-glass" as 200. Run it on a fresh cluster. |
| 5 | **The Secrets page promised "replaced or deleted" but had no Replace.** | Rotating a key meant deleting it, re-adding it, and re-pointing every slot that used it. | Replace added (see §2). |

Bugs 3 and 6–12 were found by the live end-to-end and k3d runs. Tests: three new integration tests cover bugs 1 and 2, and Anupam's test covers bug 6. Two existing assertions were loosened to tolerate the additive `org_name` field.

### Follow-ups, now fixed

- **Failed resumes can be retried.** `POST /tenants/{org}/resumes/{resume_id}/retry` (`candidate:write`) re-reads a failed resume from its stored PDF. The desktop app shows a "Resumes that couldn't be read" card on the job page (Retry and Retry all), a Retry button in the upload table and on the application's resume card, and refreshes the job when an upload finishes. Credit and rate limits themselves are left to the provider account.
- **Failures read like sentences.** Provider errors (402 credit, 429, bad key, unknown model, timeouts, outages) are stored and shown as plain-language reasons with what to do next; the raw provider text stays in the worker log. Rows that failed earlier are translated when read.
- **The candidate join page is locked down.** Its script and styles moved to `/join/assets/join.{js,css}`. The page and its assets are served with a CSP (`default-src 'none'`, scripts only from the API and jsDelivr, `connect-src` limited to the API and the configured LiveKit host), `Referrer-Policy: no-referrer` (the invite token is in the URL), `X-Frame-Options: DENY` and a microphone-only `Permissions-Policy`. `livekit-client` is pinned with Subresource Integrity.
- **The closing screen follows the outcome.** `GET /public/invites/{token}` now returns `outcome` and `callback_at` once a call is over. After a callback request the page says when the fresh link will arrive; after a call that ended early it offers to start again.
- **File pickers match the app.** The "Choose file" button uses the primary blue style.

### Found, not fixed here

- **Recording consent was sometimes assumed, not asked** (one of two live calls; the other asked properly). With `openai/gpt-5.4-nano`, the agent called `recording_consent(granted=True)` after the candidate said "yes, now is a good time", and told them "I have your permission to record". Nothing is recorded today (`RECORDING_ENABLED=false`) and consent isn't persisted, so there's no impact yet. It must be fixed before Phase 6 (recording): either a stronger call model, or an agent that asks for consent as its own step and records it only on an explicit answer.
- **"Goodbye reply timed out".** The agent's `end_call` waits up to 8 s for the goodbye speech to be created, and logged a timeout even though the goodbye was spoken. It's harmless, since the call still ends, but the event wiring in `HRScreenerAgent._end_session_after_reply` should be checked.


## 4. Checklist: what you need for this to work

### One-time setup
- [ ] `.env` created from `.env.example`, with:
  - [ ] `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`: the call room
  - [ ] `DEEPGRAM_API_KEY`: speech to text (platform default)
  - [ ] `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_CALL_MODEL`, `LLM_SUMMARY_MODEL`: conversation, summaries, resume reading and scoring, assistant (platform default)
  - [ ] `TTS_API_KEY` (and optionally `TTS_VOICE_ID`): the agent's voice (Cartesia, platform default)
  - [ ] `PROVIDER_ENCRYPTION_KEY`: a Fernet key; without it tenant secrets can't be stored
  - [ ] `INVITE_SIGNING_KEY`: at least 32 characters; without it email screenings return 503
  - [ ] `AGENT_API_TOKEN`: must differ from `INTERNAL_API_TOKEN`; without it the agent can't fetch provider keys
  - [ ] `SMTP_*`: Mailpit locally; a real SMTP server in production
  - [ ] `PUBLIC_BASE_URL`: where candidates open `/join/…`; must be reachable by candidates
- [ ] If your Postgres volume was migrated before #15 merged (our old `0003`), recreate it: `docker compose down -v`.
- [ ] If your Keycloak volume predates #15/#18, recreate it so the realm (`aihr-desktop` client, users) is re-imported.

### Code that must be on `main`
- [ ] This branch: fixes 1–5 and the desktop screens
- [ ] The STT fix (bug 6, `b673208`), from this branch or Anupam's `fix-llm-base-url-leaking-into-stt`; without it no voice call works through a gateway

### Bring it up
- [ ] `make dev`: stack up, migrated, seeded, owner bootstrapped, recruiter and viewer invited (needs fix 3)
- [ ] `docker compose --profile agent up -d agent-worker`: the voice agent; its logs should show `registered worker`
- [ ] `make desktop`: sign in as `owner`, `recruiter` or `viewer` (password = username)

### Use it (recruiter)
- [ ] A job exists (Jobs → New job, or the AI draft)
- [ ] The candidate has an application for the job (single add, CSV import, bulk resume upload, or Other jobs)
- [ ] The candidate's resume is **ready** (Attach resume; extraction runs through the LLM)
- [ ] Optional: per-job providers (Providers, or job → provider settings); otherwise the platform defaults from `.env` apply
- [ ] Send email invite → the email arrives (Mailpit: http://localhost:8025) → the candidate opens the link → Join → talks to the agent
- [ ] After the call: transcript, AI summary, rubric and post-call score appear on the call and application

### Use it (owner or admin)
- [ ] Team: invite people and set roles per tenant
- [ ] Secrets: add, replace or delete provider keys (owner only)
- [ ] Provider defaults (account) and Providers (tenant)
- [ ] New tenant from the organization switcher (needs fix 1)

### Before production
- [ ] Phone screenings (Twilio/SIP) are still not built; the API returns 501
- [ ] `PUBLIC_BASE_URL`, SMTP and the Keycloak issuer set for the real domain
- [ ] Desktop packaging (signed `.dmg`/`.exe`, icon) not done
- [ ] OPA `self_routes` and the `aihr-public` gateway route deployed (in #15), and the dry-run rollout from `deploy/README.md` followed

## 5. Testing

See the PR description for the run on this branch.
