# Owner coordination over BRODEC

The verified owner's private BRODEC message can send a note or steer to existing ghost work without a second confirmation. The bridge keeps its existing owner, private-room and cross-signed-device checks. Its authenticated `/v1/intake` call carries only the owner's own words and the Matrix event ID. A bounded command is handled before the lead's model queue, so a full queue or unavailable model does not prevent routine coordination.

Accepted commands, case insensitive, with optional `please`, `can you`, `could you`, or `go ahead and`:

- `Nudge them` or `Nudge them and push them to move forward`: actionable open fleet-task sessions in this conversation's company. Broad nudges exclude the done, proposed, not_yet, cancelled, canceled, merged and closed lanes even when `closed_at` is absent. An explicitly named open session can still receive a note in those lanes.
- `Nudge all stalled ghosts`: open fleet tasks whose current lane is blocked, needs_you, lead, failed, waiting or paused.
- `Nudge GS-123` or `Nudge GS-123, GS-124`: named open sessions only.
- `Message GS-123: Check the staging result.` (also `Tell` or `Send a note to`).
- `Steer GS-123: Use staging for this ticket.`: the existing steering capability must be enabled; its acknowledgment says what changed and whether it conflicts with the ticket.

`Ping` is also accepted for a nudge. Commands must match the entire message. Questions, negations, quoted commands, appended actions and arbitrary controls are not accepted by this path. This is intentionally a bounded command interface, not a natural-language grant of general execution. Other owner requests continue through the existing lead policy. It does not create runs, resume paused work, approve requests, change credentials, or authorize money operations.

## Authorization and delivery

The session store's writer API adds `POST /v1/coordinate` with `{text, ref, provenance, channel}`. Only a lead writer with an explicit single-owner `subs` binding can call it. The tenant comes from that writer's configuration, never the request. The owner must still have the owner role at execution time; the provenance must be `owner_verified`, the channel `brodec-dm`, and the ref a Matrix event ID. Ordinary lead writers remain unable to coordinate until explicitly bound. No owner access token is given to a brain or ghost.

The store re-parses the bounded command. Migration 079 records the authenticated owner, original event reference, digest, message and fixed recipient rows before sending anything. A supervised store worker delivers at most 25 recipients per pass independently of the intake and model queue, and resumes pending rows after restart. It checks the current owner binding before each delivery. An event replay uses the same snapshot and per-recipient message keys, including after a message was committed but its receipt was not. Changed text under the same event ID conflicts. Broad commands have no 100-recipient cutoff; explicit lists accept up to 100 IDs within the text limit. Closed work and other tenants are excluded. Notes use the existing mailbox, rate limits, holds, expiry, ghost inbox and note acknowledgments. They preserve the ticket's acceptance and approval boundaries.

The durable target rows record each message ID, actual state and delivery timing. Intake performs no delivery loop: it returns aggregate counts and at most 25 receipt samples, keeping the response below the lead's 128 KiB limit and avoiding fleet-size-dependent delivery work inside its four-second call. `pending` means the store accepted the command but has not yet recorded delivery for those recipients; it is never counted as a message queued for a ghost. `now` means a ghost was recently active at delivery and can read before its next step; it does not prove the note was read. `next_run` means a note queued for a future run; it does not start one. Held, refused, ended and no-longer-deliverable recipients are counted separately. The lead logs that acknowledgment and returns outcome `coordinated` with the counts. Reposting the original authenticated event returns the current aggregate and the same fixed recipient set; the per-session messages remain readable through the existing API. The bridge tells the brain to report pending delivery separately. A timeout is unconfirmed, never a successful nudge.

## Integration and live QA

Build and publish the changed session-store, lead and BRODEC bridge through their existing CI. Follow infrastructure's deployment order: roll out the lead and bridge first; once the lead is Ready on its new digest, roll out the store with additive migration 079 outside its nightly dump window. In infrastructure, pin verified main-build image digests. After all three are Ready, enable `ownerCoordination.enabled` in `helm/session-store` and apply the updated brain configuration seed. `tenants.<slug>.coordinationOwner` must name the same owner served by the verified BRODEC lead and the bridge account mapping. The chart checks that it is an owner and a bridge-served account. The default stays disabled so the existing pinned store image is not given an unsupported configuration field. No new credential is needed and the brain's MCP allowlist remains read-only; the authenticated lead path performs the action.

The current infrastructure mapping covers both Bromigos and EXAMPLECO: the bridge serves the same verified owner in each company's conversation and routes each to its own lead token. `ownerCoordination.leadCompanies` mirrors those configured lead routes, and each tenant has its own `coordinationOwner`. The bridge's separate answer-relay/read tenancy is not widened. Another company needs a verified bridge lead route, an owner membership and an explicit owner binding; enabling this feature alone grants nothing to an unbound lead.

After parent integration and GitOps rollout:

1. From the owner's verified private conversation, send `Nudge GS-<an open session>`. Expect a durable command acknowledgment with an awaiting-delivery count or recorded active/next-run counts, with no confirmation request. Awaiting delivery does not mean the ghost has a queued note yet.
2. Inspect that session's messages through `bromigos ghosts messages` or SHIFT. The message must carry the owner identity and the receipt's message ID. A running ghost's next inbox step should deliver it; check read/reply state separately.
3. Send `Steer GS-<a steer-enabled session>: <an in-scope direction>`. Check the acknowledgment and its conflict flag.
4. Exercise a test-account guest, group or unverified device. No owner coordination message should be delivered.
5. Replay the same event at the authenticated bridge boundary in a staging fixture. It must retain the same recipient snapshot and message IDs. A new chat message is a new command and remains subject to mailbox rate limits.
6. Repeat the scoped command in the EXAMPLECO conversation selected with `/company EXAMPLECO`. Only EXAMPLECO's sessions may receive it, even when both companies have the same owner.

Local regression: `SESSIONS_TEST_DSN=<isolated Postgres> python -m unittest discover -s sessions/tests -p test_coordination.py -v`. It drives real writer and lead HTTP listeners, Postgres, the ghost inbox, steering acknowledgment, rejected authorization, duplicate commands and lead restart with a full model queue.
