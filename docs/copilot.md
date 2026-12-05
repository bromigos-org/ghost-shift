# The Copilot plan

The owner pays for GitHub Copilot Max. The lab's model gateway serves its models as `copilot-<id>` (the lab's `helm/litellm-wrapper`, the lab's `docs/ai-model-stack.md` "Copilot"). The engine uses them where they add capacity or a second opinion, and never as the only path for anything.

## What the plan is

From GitHub's docs, read 2026-12-02:
- 20,000 AI credits a month (10,000 base and 10,000 flex), $100 a month; 1 credit is $0.01 ([plans](https://docs.github.com/en/copilot/get-started/plans), [billing for individuals](https://docs.github.com/en/copilot/concepts/billing-and-usage/individuals/billing)).
- Every request is billed per token at the model's published price ([models and pricing](https://docs.github.com/en/copilot/reference/copilot-billing/models-and-pricing)). In $ per million tokens, input and output:
  - GPT-6.2 Sol: 2 and 10. One gate call of about 100k tokens in and 3k out is about 23 credits.
  - Gemini 4 Neon: 3 and 15.
  - Claude Sonnet 5.5: 2 and 10.
- The allowance resets at 00:00 UTC on the first of each month, and what is left is forfeited.
- Past the allowance, GitHub bills an additional-usage budget if the owner set one above $0; otherwise it refuses.
- The owner's own editor use draws on the same allowance.

So it is metered, not a free pool. Bulk, research and triage stay on the lab's model.

## Where the engine uses it

Business.yml, Bromigos:

| Where | Order | The Copilot part |
|---|---|---|
| The gate (`review.gate_fallback_models`) | `gpt-6.2-sol`, `gpt-5.6-sol` (both the ChatGPT plan), then `copilot-gpt-6.2-sol`, then `copilot-gemini-4-neon` | The same GPT-6.2 Sol on another allowance, then a Gemini second opinion. Asked only when the models before it cannot serve. |
| A frontier scheduled job (`schedule_local.gateway_fallback_models`) | a Claude account with room, else `gpt-6.2-sol` through the gateway, then `copilot-claude-sonnet-5.5`, then the lab's `hive` | One more frontier model before the lab's ([schedules.md](schedules.md#claude-in-order)). |
| The design judge | `review.vision_model` alone | None: the judge asks one model (below). |
| Writers | unchanged | None. |

**Never the writer's family.** A Copilot route's name says its family after the prefix: `copilot-claude-…` is Claude, `copilot-gpt-…` GPT, `copilot-gemini-…` Gemini. `review.model_families` names the three in use as well.
- The gate of every writer is filtered by family, fail closed: a model whose family is not known is never taken for another. So a Copilot-served Claude never gates a change Claude wrote.
- Gemini is a family that reviews and never writes (`verdict.REVIEW_FAMILIES`).
- Until 2026-12-02 a Claude-written change's gate list was not filtered at all. That was fixed apart from this work, with its own test (`tests/test_gate_family.py`).

**Never the only path.** `config.py` refuses a Copilot model as `review.gate_model`, `review.prefilter_model`, `review.vision_model`, `agent_model`, `work_gpt.model`, `work_local.model`, or any `schedule_local` model other than a fallback.

**When the plan says no.** A Copilot route that answers that the allowance is spent (HTTP 402, or GitHub's quota words), that the sign-in is refused (401), or with a rate limit is treated as not there:
- The gate asks the next model at once, with no second try. Its note, which goes into the run's record and the Reviews ledger, says which model gave the verdict and why the ones before it did not, for example: "the verdict is from the fallback model copilot-gemini-4-neon (…; copilot-gpt-6.2-sol: the gateway answered HTTP 402: the Copilot plan's allowance is spent …)".
- A scheduled job goes on to the lab's model, and its digest's first line says which models could not answer and why.

## The switch

`copilot.on` in business.yml is the one switch. With `false`, or with no `copilot` block, the configuration takes every `copilot-` model out of every list, so nothing asks one. The owner turns it.

## Counting

The gateway counts. LiteLLM prices each request at GitHub's published rates (its own model map) and keeps it per route and key, in Prometheus and in its spend logs.

The shift doctor's `copilot` check reads the month so far through the account broker's `copilot_credits_month`. That is an optional lab query, the lab's `helm/agent-broker` `observe`: the spend counter summed hour by hour since 00:00 UTC on the first, times 100.

The same run keeps the month's total in the doctor's state (`plans.copilot`: credits used, the allowance, the month, when it was read; `doctor.plan_readings`), and each tick's session step sends it to the session store as the Copilot plan's reading (`account.usage`, engine `copilot`; `storesources.plan_events`), which the subscriptions widget draws as "6,230 of 20,000 credits this month · an estimate". A run that could not read the lab keeps the last reading.

The check raises a ticket for a person in this repository, once per month and threshold:
- when the month passes **half** and **four fifths** of `copilot.plan_credits` (20,000);
- when the engine's own keys (the business's aliases, `bromigos-…`) pass **`copilot.engine_monthly_credits`**: the owner's optional line, unset (0) by default.

It is an estimate. It is not GitHub's meter, and the owner's editor use is not in it; GitHub's billing page is the truth. The notices stop nothing: a budget, the switch and the line are the owner's.

## Not built yet

- **A fallback for the design judge.** `visionjudge.judge` asks one model (`review.vision_model`) and answers "unavailable" when it cannot. A fallback would take:
  - `review.vision_fallback_models` in config.py;
  - a loop in `judge` and `describe` like the gate's `ask_gate`, moving on only when the model cannot serve;
  - the family check against the author for each one (visionjudge's own `family()` would need the `copilot-` prefix);
  - the key's model list: the review-gate keys would add `copilot-gemini-4-neon`, which already reads pictures.
- **The doctor's notice in the company's channel.** The doctor's findings reach a ticket, not the company's must-see channel ([sessions.md](sessions.md#the-companys-must-see-notices): the doctor's findings do not reach the store yet).
- **A stop at the owner's line.** Today the line raises a notice. Stopping at it would need the count where the gate and the schedules decide: the account broker, which already reads the lab's numbers, could answer a review-gate or schedule-local ticket with "Copilot: no room".
