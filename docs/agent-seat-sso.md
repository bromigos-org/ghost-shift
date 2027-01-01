# Agent seats sign in with no password: the lab as their single sign-on

Approved by the owner on 2026-12-09: item 11 of the 2026-12-09 research on the agent desk and meeting bots. The company's agent seat in Google Workspace (for example `seat@example.com`) signs in through our lab instead of a password. VECTOR's desk then signs the seat in by itself whenever Google asks, with no password, no 2-step code and no person at the wheel. This is the pattern Recall.ai and Attendee use for their meeting bots.

## In short

- **Who uses it.** Only the agent seats. In each company's Google Admin, an SSO profile that points at our lab is assigned to one organisational unit, `Agents`, which holds the seats and nothing else. The founders stay where they are, on Google's own sign-in.
- **Who answers it.** Our lab, as a small SAML identity provider inside the account broker (`broker/seat_sso.py`). Its sign-in page, `https://seat-sso.bromigos.org/<company>/sso`, is not served anywhere on the network. Only the desk's own Chrome answers it (`desk/seatsso.py`), through deskd, which alone holds the desk's seat key.
- **Where the key is.** The connections receiver creates the key and writes it once to Vault, `fleet/generated/<company>/seat-sso`. It never reads it back. From then on the broker holds the key, and the receiver is given only the certificate.
- **What the lab signs for.** Only the SSO profile and the seat that an owner recorded after making the profile in Google Admin (`bromigos desk sso`, step 4). Until a profile is recorded, the broker signs nothing. The lab-infra switch `seatSso.enabled` stays off until the owner's steps are done.
- **What the owner does.** Once per company, as a super admin of its Workspace: `bromigos desk sso --company <company>`. It prints the values, saves the certificate and opens each Admin page in turn ([below](#the-owners-one-time-steps)).
- **What it can never do.** Sign in a founder. Our lab signs only for the company's one configured seat, and only toward a per-unit profile. Google accepts our signature only for users whose profile is ours. The founders' unit has no profile. We never use the legacy domain-wide profile, which would apply to every account ([security review](#security-review)).

## How a sign-in goes

```
 desk's Chrome                Google                              broker (lab)
 ─────────────                ──────                              ────────────
 1. myaccount.google.com ───► signed out: identifier page
 2. types the seat's address, Next
                              the seat's unit has our profile:
 3. ◄── redirect ─────────── https://seat-sso.bromigos.org/<co>/sso?SAMLRequest=…&RelayState=…
    (paused in Chrome by DevTools' Fetch domain, over deskd's pipe; never leaves the desk)
 4. seatsso.py hands the address to deskd; deskd:
    POST /v1/session/desk/seat-sign-in {url} + X-Seat-Key ─────────► checks, signs for the seat
 5. ◄──────────────────────────────────────────────── {acs, saml_response, relay_state}
 6. fulfils the paused request with a page that posts the response to Google's ACS
 7. ──── POST SAMLResponse ──► checks our signature with the certificate it holds
 8. ◄── myaccount.google.com: signed in
```

1. **When.** At the start of every call's desk, in the background, so the seat is signed in before anyone joins. Again whenever Meet's join says the seat is not signed in: the desk signs it in and joins the same call again, once (`deskd.SeatAuto`, `InCall._sign_in_and_join`). A seat that is still signed in costs one page load and nothing else: the broker is not asked.
2. **The page Google sends.** Google's redirect binding carries the request as `SAMLRequest` (deflated, base64) and `RelayState`. Chrome pauses that request before any network is touched (the DevTools Fetch domain, which also catches it as the target of Google's own HTTP redirect; Playwright's `route` does not, and a test pins this). seatsso.py hands the whole address, and nothing else, to deskd on its stdout. deskd asks the broker with the seat key and hands the answer back on seatsso.py's stdin.
3. **What the broker signs.** A SAML 2.0 Response with one Assertion. The subject is the seat (NameID format `emailAddress`). The audience is the recorded profile's SP entity ID. The recipient and destination are its ACS. Both come from the owner's record, never from the request, and the request must name exactly those. The conditions carry `OneTimeUse`. `InResponseTo` is the request's ID. The assertion is valid for 5 minutes, with 1 minute of clock skew. Both the Assertion and the Response are signed with RSA-SHA256 and exclusive canonicalisation (`signxml`, Apache-2.0, with `lxml`). Tests check both signatures with the certificate alone, using signxml's verifier and `xmlsec1`.
4. **Back to Google.** The desk answers the paused request with a page that posts the response to Google's ACS (SAML's POST binding). Google checks the signature against the certificate in the profile and signs the seat in. Then it sends Chrome to the `RelayState` address (the Google Account page).
5. **What the desk says.** One of `signed_in`, `refused` (with the broker's reason), `no_profile` (Google asked for a password, so the seat's unit has no profile yet), `not_sent`, `not_finished` (Google showed a page of its own after the sign-in, such as the first-time welcome, which an owner clicks through once over the wheel), or `failed`. The board shows the seat's state, and the shift doctor's `desk_seat` check reads it as before.

Without the lab's sign-in (no seat in the settings, no key or no recorded profile yet, no seat key, or an older broker), nothing changes: the desk says `off` and the seat is signed in by hand as before (`bromigos desk sign-in`, [desk.md](desk.md#signing-the-seat-in)).

## Which identity provider serves the SAML

**Not the platform's account system.** auth.bromigos.org is Ory Kratos and Hydra (bromigos-org/platform `identity/`). Hydra speaks OAuth 2.0 and OpenID Connect only. Neither Kratos nor Hydra can be a SAML identity provider, and Ory's SAML work (Ory Polis, formerly BoxyHQ's SAML Jackson) points the other way: it lets an app take SAML sign-ins from a company's IdP.

**Not Google's custom OIDC profile either**, although Workspace now takes one and Hydra could serve it. Three reasons:

- **It would put a backdoor in the customer account system.** The seat would have to be a Kratos identity whose session the desk can get without a person. That is a password-less path into the same system our customers and founders sign in to, run on Cloud Run outside the lab.
- **Kratos allows open registration.** Google matches the OIDC `email` claim to a Workspace user. An account that verifies a seat's address (the agents read their own mail) would sign in as the seat.
- **Google's servers would have to reach our token endpoint**, while the SAML redirect and POST bindings pass only through the seat's browser. With SAML, our IdP needs no public endpoint at all.

**So: a small SAML bridge in the account broker** (`broker/seat_sso.py`, about 400 lines). The broker already holds each company's credentials in the lab, already gives the desk a session grant, and already audits every grant's call. The new code is the request parser, the response builder and the checks. The XML signature is `signxml`'s.

## The key: where it lives, how it gets there, how it is rotated

| What | Where | Who can read it |
| --- | --- | --- |
| The private key (RSA-2048, PKCS#8 PEM) | Vault KV v2 `secret/fleet/generated/<company>/seat-sso`, field `value` | The lab's secret store, which copies it into the broker's pod as `/seat-sso/<company>/seat_sso_key` |
| Its certificate (self-signed, 10 years, SHA-256) | The same entry, field `certificate` | The broker (`seat_sso_certificate`), the connections receiver (`/seat-sso/<company>/certificate`), the owner through `bromigos desk sso`, and Google |
| The recorded profile (`{seat, sp_entity_id, acs}`, JSON) | `secret/fleet/generated/<company>/seat-sso-profile`, field `value`, written once by the receiver on an owner's word | The broker (`seat_sso_profile`) |

- **Made by the lab's own code, once.** The connections receiver makes it as a generated secret of the new kind `saml-key` (`sessions/connect.py` `seat_sso_pair`). The key and its certificate go in one entry, so the two never part. The receiver makes it when it starts, or when an owner runs `bromigos company setup <company>`. The write is create-only, with check-and-set 0, under the receiver's existing policy on `generated/+/+`. The receiver holds the key only in memory while it makes it, and never reads it back. The recorded profile goes the same way (`POST /v1/connect/seat-sso/profile`, owners only, create-only). **No Vault policy or role changes.** The lab-infra chart lists `seat-sso` (`saml-key`) in each company's `generated` list, and maps the two fields: both to the broker, the certificate alone to the receiver.
- **Read on every use.** The broker reads both files each time it signs, and checks that the key is RSA of at least 2048 bits and that the certificate is the key's own. A new key counts within the secret store's copy interval (about 10 minutes), with no restart. A key problem goes into the broker's credential book as `seat_sso`, which the shift doctor reads. The connections list gets a `seat_sso` row with the seat, its state and the start of the certificate's SHA-256.
- **A lost key** (the entry destroyed, the Vault restored without it). Sign-ins fail closed: the broker has no key and says so. The desk falls back to the seat's existing browser session, and then to `bromigos desk sign-in`. To recover, an owner runs `bromigos company setup <company>`, and the receiver makes a new pair. Then `bromigos desk sso --company <company>` saves the new certificate: upload it to the profile and delete the old one. Google holds up to two certificates per profile.
- **A key that may have leaked.** Cut it off at Google first, because that is immediate. In Google Admin, delete the old certificate from the profile, or set the `Agents` unit's assignment to None. Then destroy the Vault entry with the owner's own Vault token: `vault kv metadata delete secret/fleet/generated/<company>/seat-sso`. That is a write outside merged code, so it is the owner's, like every Vault change. Then follow the lost-key steps. A leaked key can sign in only the agent seats of that one company, never a founder ([below](#security-review)).
- **Planned rotation** (no deadline; the certificate lasts 10 years). Same as a lost key. Because Google holds two certificates, the order "upload the new one, then delete the old one" never breaks a sign-in.

## Security review

**Who can get a seat signed in.** Only a running desk of that company. Every condition below must hold, and the broker checks each one (`SessionPort.desk_seat`, `SeatSso.mint`):

1. **A desk's session grant.** The grant is the purpose `desk` grant that the broker issued to that run's trusted ticket job. The Desk workflow is started by an owner's signed request, or by the seat's own calendar invitation, and every grant lives only for its run. Any other grant (a writer's, a schedule's) gets 404.
2. **Its own company only.** The company comes from the grant. The sign-in page's path must name that same company.
3. **The seat only.** The subject is the company's configured seat (`meet.seat` in the broker's Google settings), never a name from the request. A request that names any other subject is refused (`not_the_seat`).
4. **The owner's recorded profile only, and nothing without it.** The request's issuer and ACS must be exactly the recorded SP entity ID and ACS (`not_the_profile`). The response names the recorded ones. Both must be one of Google's exact shapes, `https://accounts.google.com/samlrp/acs?rpid=<id>` or `.../samlrp/<id>/acs`, with one profile id of letters, digits, `_` and `-`. That means no `.`, no `..`, no extra path and no query but that `rpid`. The legacy profile's ACS and issuer (`/a/<domain>/acs` anywhere in the path, `google.com`, `google.com/a/<domain>`) are refused (`legacy_profile`), so `samlrp/../a/<domain>/acs` is refused too. Only an owner records the profile, through the receiver with their own Bromigos sign-in. The record is create-only: neither the desk, the broker nor a ghost can change it.
5. **The seat the owner recorded, on the company's own domain.** The broker's seat (`meet.seat`) must equal the recorded seat (`not_the_recorded_seat`) and be an address of the company's own Google domains (`not_own_domain`). The receiver checks the same when the owner records it. So the owner's record is the allowlist, and a merged change to `meet.seat` alone signs no one.
6. **Deskd's seat key, never the grant alone.** The desk's brain runs as a Unix user of its own and cannot read the session grant ([What the model cannot reach](#what-the-model-cannot-reach)); the seat key is a second wall, for a brain that got the grant some other way. So signing also takes a seat key that the broker hands out once per grant, and only before that grant's first other use (`seat-key`; `key_already_handed`, `grant_already_used`). deskd asks for it first thing, before the brain starts. It keeps the key in its own memory, makes itself not dumpable (`prctl PR_SET_DUMPABLE 0`, so `/proc/<pid>/mem` and `environ` are closed even to its own user's other processes), and sends it only as `X-Seat-Key`. seatsso.py never holds it, and runs without either grant file in its environment, from code deskd read before the brain started. A second ask for the key is refused and reported on the call's session.
7. **Once, fresh and few.** Each request ID is answered once (`answered_before`). A request more than 10 minutes old is refused. The broker signs at most 6 sign-ins an hour per company. The answered IDs, the hour's signings, the seat keys handed and each grant's "used" flag go in the broker's state file (state.py), so a restart keeps them. A grant restored from an older file counts as used. The desk asks at most twice in one sign-in.

**What is recorded.** Every sign-in, signed or refused, writes:

- **a broker log line**: route, decision, reason, business, run and attempt, seat, the assertion's ID, a hash of the request's ID, and the ACS. Never the response or the key.
- **a report on the call's session**: "The lab signed VECTOR's seat (…) in to Google with its single sign-on…", or why not. The founders see it in the call's timeline.
- **an entry in the credential book**: the last good signing, or the last key problem.

Google keeps its own login audit for the seat (Admin console > Reporting > Audit > Login), which shows the SAML sign-ins.

**Why it can never become a backdoor to the founders' accounts.**

- **Google decides whom our signature can sign in, and that is only the `Agents` unit.** A third-party SSO profile applies to the units or groups it is assigned to. Google sends only those users to our page, and accepts our assertion only at that profile's own ACS, checked against that profile's certificate. The founders' unit stays on "None", which means Google's own password and 2-step sign-in.
- **The legacy profile is never used, and the broker refuses it.** Recall's warning about using a company's own Workspace is about the legacy profile: Google takes an assertion at the legacy ACS for any user of the domain, super admins included. We never set it up. Even if someone did, the broker never signs toward it.
- **Super admins.** The founders are super admins, and they stay outside the `Agents` unit. `bromigos desk sso` says that nothing but seats goes in it. Google treats super admins' SSO separately again (its "Set up SSO" page). We don't rely on that.
- **The seat must not be an admin.** Recall reports that admin seats break the flow, and an admin seat would turn "sign in the seat" into "administer the domain".
- **Changing who uses the profile takes a super admin.** That means assigning it elsewhere, or moving a founder into `Agents`. Only the founders can do either, in Google Admin, under their own 2-step sign-in. Nothing in the lab holds a Google credential that can change SSO settings. The broker's Google tokens have no `cloud-identity.inboundsso` scope, and none is ever stored.
- **The key stays in the lab.** The receiver creates it and writes it once to Vault, and the broker's pod gets a copy. After that the receiver is given only the certificate, and the desk and the CLI get only the certificate. A copy of the certificate is harmless.
- **Changing the broker's settings is not enough.** Suppose someone changed `meet.seat` to a founder's address through a merged lab-infra change. Google would still refuse the assertion, because that founder's unit has no profile.

### What the model cannot reach

From the review of this work (control#2148): the desk's model (the Claude CLI) ran as deskd's own Unix user, so code it planted could act as deskd; and Chrome's DevTools port (127.0.0.1:9222) had no authentication, so any process on the machine could read the signed-in seat's cookies. Both are closed ([desk.md](desk.md#the-models-own-user)):

- **The model is a user of its own**, `desk-model`, and so is every tool it runs (its shell, its MCP servers, the terminal people see). It cannot read the session and media grants, the gateway key, Chrome's profile, deskd's folder or the display's cookie. It cannot replace anything deskd runs: the desk's code and kit are written by no one but deskd's user. deskd checks this as the model's user before the brain starts, and does not start it otherwise.
- **The model asks deskd** for what it does on the desk (show a page, type, click, present, chat, …) over deskd's API, which takes only the model's user, only listed actions, one audit line each. The ghosts tool's broker calls go through the same API, and deskd adds the grant, on that tool's routes only: never `seat-key`, `seat-sign-in`, the desk's stop or the media store.
- **Chrome opens no debugging port.** DevTools is a pipe only deskd holds (`--remote-debugging-pipe`, `desk/devtools.py`). seatsso.py and meet.py reach it through a WebSocket that only deskd's user may open, with a secret only deskd's children get, and no browser's request. The model, even with the address and the secret, is closed at once.

`tests/test_desk_model_user.py` proves these as another user when the machine allows it (root, or a user namespace with subordinate ids), and runs Playwright's meet.py through deskd's DevTools against a real headless Chrome.

**Residual risks, accepted.**

- **The brain drives the seat's Chrome.** That is the desk's job: through deskd it opens pages, types and clicks in the browser signed in as the seat, so it can act as the seat in a page, as it could with the manual sign-in. It cannot read the seat's cookies or reach DevTools (below). The browser's own menu can still open Developer tools with left clicks; Chrome's `DeveloperToolsAvailability` policy is the next step, once it is proven not to close deskd's DevTools pipe ([desk.md](desk.md#who-can-drive-the-browser)).
- **The shared secret store has no namespace limit.** The cluster's one `ClusterSecretStore` (`vault`) reads every path under its Vault role for any namespace's ExternalSecret. A manifest merged into any namespace could therefore copy `generated/<company>/seat-sso` out, and the key would be wherever that manifest put it. Today only merged lab-infra changes create ExternalSecrets, and they are reviewed. A per-namespace store with its own Vault role (the owner's, since roles are his) would close it, and it is listed as a follow-up for the lab.

- **One company's key signs that company's seats.** Anyone holding it can sign in that company's agent seat. Agent seats have no admin role and hold only what the agents already reach.
- **Google's second risk queue.** Signing in removes Meet's "unsigned participant" warning, but not Meet's separate "potential risk" screening. That is unchanged.
- **Recall advises a separate Workspace on its own domain** for its customers, because it cannot see how each company's Workspace is set up. We choose one unit in the company's own Workspace (option (b)), so the seat stays "in the organisation" and Meet admits it without a knock. The checks above, and the owner steps' "nothing else goes in `Agents`" rule, are what make that safe for us.

## The owner's one-time steps

Run this once per company's Workspace (Bromigos, NORTHWIND), as a super admin of that Workspace, after the lab has made the key (the receiver makes it when it starts with the new settings). The broker side stays off (`seatSso.enabled: false` in the lab-infra values) until these steps are done:

```sh
COMPANY=bromigos   # the company whose Workspace this is: bromigos or northwind
bromigos desk sso --company "$COMPANY"
```

It saves the certificate to `$COMPANY-agent-seats-sso.pem`, prints each value, and opens each page, waiting for Enter:

1. **The unit.** [admin.google.com/ac/orgunits](https://admin.google.com/ac/orgunits): Create an organisational unit named `Agents` under the top unit. Nothing else goes in it.
2. **The seat in it.** [admin.google.com/ac/users](https://admin.google.com/ac/users): open the seat, choose Change organizational unit, and pick `Agents`. The seat must not be an admin.
3. **The profile.** [admin.google.com/ac/security/sso](https://admin.google.com/ac/security/sso): go to Third-party SSO profiles and choose **Add SAML profile**, never the legacy profile. Enter:
   - Name: `Bromigos lab: agent seats`
   - IdP entity ID: `https://seat-sso.bromigos.org/<company>`
   - Sign-in page URL: `https://seat-sso.bromigos.org/<company>/sso`
   - Sign-out and change-password URLs: leave them empty.
   - Certificate: upload the saved `.pem` file.

   Save. Google then shows the profile's SP details. The command asks for its **Entity ID** and **ACS URL**: paste them in. It records them, with the seat, through the receiver (`POST /v1/connect/seat-sso/profile`). That record is written once, and the lab signs for nothing else. To record another, first remove the old record with your own Vault login (the command prints the line).
4. **The assignment.** On the same page, choose Manage SSO profile assignments, then `Agents`, then Another SSO profile, then the new profile, with "Users enter their Google username, then get redirected to this IdP". Save. Leave the top unit on None.
5. **Switched on.** The lab's next lab-infra change turns on `seatSso.enabled` for that company. That is the builders' work, not yours.
6. **The first time only.** If the seat has never signed in, Google shows its welcome page once after the first sign-in. Run `bromigos desk sign-in --company <company>` and press the welcome page's button over the wheel. You type no password: the lab signs the seat in.

**Next: through the Admin APIs, with one consent.** Steps 1 to 4 map onto Google's APIs:

- the Directory API, for the unit and moving the seat (`admin.directory.orgunit`, `admin.directory.user`);
- the Cloud Identity API, for the profile, its certificate and its assignment (`inboundSamlSsoProfiles.create`, `inboundSamlSsoProfiles.idpCredentials.add`, `inboundSsoAssignments.create` with `targetOrgUnit` and `ssoMode: SAML_SSO`, scope `cloud-identity.inboundsso`).

The receiver already runs a founder's Google consent with the company's own OAuth client (`bromigos connect google`). A one-time flow of the same kind would ask a super admin for those scopes, make the four changes, record them on the company's record, and **keep no token**. It needs the Cloud Identity API enabled on the company's Google Cloud project, and those scopes allowed on its consent screen. That is a follow-up ticket, and until it lands, the printed steps above are the path.

## Where each part is

| Part | File | Tests |
| --- | --- | --- |
| The broker's SAML sign-in | `broker/seat_sso.py`; routes in `broker/broker.py` (`SessionPort.desk_seat`); the `seat_sso` row in `broker/connections.py` | `broker/tests/test_seat_sso.py` (signatures verified by signxml and xmlsec1, every refusal, the routes) |
| The desk signs the seat in | `desk/seatsso.py` (Chrome over deskd's DevTools), `desk/deskd.py` (`SeatAuto`, `InCall._sign_in_and_join`) | `shell/tests/test_seat_sso.py` (headless Chromium against a stand-in Google, through its redirect), `tests/test_desk.py` `SeatSignsItselfIn` |
| The model cannot reach the grant, the profile or DevTools | `desk/modeluser.py`, `desk/devtools.py`, `desk/deskd.py` (`serve_api`, `API_ACTIONS`, `Audit`, `GHOSTS_ROUTES`), `desk/ensure-desk.sh` | `tests/test_desk_model_user.py` |
| The key, made once | `sessions/connect.py` (`saml-key`, `POST /v1/connect/seat-sso`) | `sessions/tests/test_connect.py` `SeatSsoKey` |
| The owner's command | bromigos-org/bromigOS `bin/bromigos-desk` (`sso`) | `tests/ghosts/test_desk.py` `Sso` |
| The lab's side | bromigos-org/lab-infra `helm/agent-broker` (`seatSso`), `helm/session-store` (`generated`, the receiver's certificate) | the charts' tests |

## Sources

- Recall.ai, Google Meet sign-in setup: <https://docs.recall.ai/docs/google-meet-login-getting-started> (the legacy profile applies to every account, even when scoped to a unit; the seat must not be an admin; sign in once by hand first; about 30 concurrent sign-ins per account).
- Attendee, signed-in bots (Elastic License 2.0: read, never reused): the same SAML pattern.
- Google, Set up SSO: <https://support.google.com/a/answer/12032922> (SAML profiles, assignments to units and groups, and the legacy profile accepting assertions for super admins).
- Google, SSO assertion requirements: <https://support.google.com/a/answer/6330801> (NameID, audience, recipient, destination).
- Cloud Identity API: `inboundSamlSsoProfiles`, `idpCredentials.add`, `inboundSsoAssignments` (<https://cloud.google.com/identity/docs/reference/rest>).
