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
| The gate (`review.gate_fallback_models`) | `gpt-6.3-astra`, `gpt-6.2-sol` (both the ChatGPT plan), then `copilot-gpt-6.2-sol`, then `copilot-gemini-4-neon`, then the lab's `qwen3.8-flash-next` | The same GPT-6.2 Sol on another allowance, then a Gemini second opinion, then the lab's own model when both plans are at their limits (2026-12-09), so a review is never held for want of a reviewer. Asked only when the models before it cannot serve; never the gate of a change the lab's model wrote. |
| A frontier scheduled job (`schedule_local.gateway_fallback_models`) | a Claude account with room, else `gpt-6.2-sol` through the gateway, then `copilot-claude-sonnet-5.5`, then the lab's `hive` | One more frontier model before the lab's ([schedules.md](schedules.md#claude-in-order)). |
| The gate of GPT's changes, high-risk paths included, and of a change both Claude and GPT wrote (`review.gpt_gate_daily`) | `copilot-gemini-4-neon-daily`, then the lab's `hive` | The same Gemini 4 Neon on a route with a budget a day ([What it may cost](#what-it-may-cost)). Past it Claude on our own accounts decides alone. |
| The second reviewer (`review.second_models`) | `copilot-gemini-4-neon`, then `copilot-claude-sonnet-5.5`, then `gpt-6.2-sol`, `copilot-gpt-6.2-sol` | Since 2026-12-16 the Copilot plan is the second seat's first choice, not a fallback: the second is never of the approving gate's family, and the gate is the ChatGPT plan's GPT, so a Copilot Gemini (or Claude) is the only other family the gateway serves. GPT-6.2 Sol, on the ChatGPT plan and then on this one, seconds only a gate of another family (Gemini's, of a change two model families wrote, or the lab's). Before, the gate's own GPT-6.2 Sol answered as the second on every Claude-written change (ticket 1541's order). |
| The design judge | `review.vision_model` alone | None: the judge asks one model (below). |
| Writers | unchanged | None. |

**Never the writer's family.** A Copilot route's name says its family after the prefix: `copilot-claude-…` is Claude, `copilot-gpt-…` GPT, `copilot-gemini-…` Gemini. `review.model_families` names the three in use as well.
- The gate of every writer is filtered by family, fail closed: a model whose family is not known is never taken for another. So a Copilot-served Claude never gates a change Claude wrote.
- Gemini is a family that reviews and never writes (`verdict.REVIEW_FAMILIES`).
- Until 2026-12-02 a Claude-written change's gate list was not filtered at all. That was fixed apart from this work, with its own test (`tests/test_gate_family.py`).

**Never the only path.** `config.py` refuses a Copilot model as `review.gate_model`, `review.prefilter_model`, `review.vision_model`, `agent_model`, `work_gpt.model`, `work_local.model`, or any `schedule_local` model other than a fallback.

**When the plan says no.** A Copilot route that answers that the allowance is spent (HTTP 402, or GitHub's quota words), that the sign-in is refused (401), or with a rate limit is treated as not there (a rate limit is never taken for a spent month, whatever its words, unless they name the plan's allowance):
- The gate asks the next model at once, with no second try. Its note, which goes into the run's record and the Reviews ledger, says which model gave the verdict and why the ones before it did not, for example: "the verdict is from the fallback model copilot-gemini-4-neon (…; copilot-gpt-6.2-sol: the gateway answered HTTP 402: the Copilot plan's allowance is spent …)".
- A scheduled job goes on to the lab's model, and its digest's first line says which models could not answer and why.

## Why it carried nothing in its first week

Read 2026-12-06 from the gateway's Prometheus counters and logs: no engine key asked a `copilot-` route from 2026-11-29 to 2026-12-06. The routes answer (one call each to `copilot-claude-sonnet-5.5` and `copilot-gemini-4-neon` through the builders' key that day: HTTP 200). They were never reached, because every list names them after the ChatGPT plan's models, and those answered: about 130M tokens on `gpt-6.2-sol` in the three days to 2026-12-06, with six mid-stream overloads and no quota refusal. The fallbacks are asked only when the models before cannot serve. When the fleet stopped, it stopped at the writers (every Claude account held), so no change reached a review. Copilot carries load only once the ChatGPT plan refuses, and the lab's writer keeps changes coming for it to review.

## What it may cost

The plan's allowance is $200 a month (20,000 credits), and everything on it counts: both companies' engines and leads, the fallbacks, the builders' tests and the owner's own editor. The gateway does not see the editor, so a part is kept back for it.

A review of a real change is about 25,700 tokens in, as the ChatGPT plan counts them (778 gate reviews, 2026-12-09 to 16). At GitHub's prices that is about $0.15 on Opus 5.5, $0.07 on Sonnet 5.5 and $0.12 to $0.17 on Gemini 4 Neon.

| What | A month at the average day of 2026-12-10 to 16 | A month at 2026-12-16's pace |
|---|---|---|
| Neon gates GPT's changes and reads the tests they edit, high-risk paths included, capped at $2.50 a day | $76 | $76 |
| Neon is the second review of Claude's high-risk changes | $33 | $133 |
| Opus on the Copilot plan for GPT's second review | $0: on our own accounts | $0: on our own accounts |
| Sonnet when no Claude account had room for two hours, taken as one review in ten | $4 | $12 |
| GPT-6.2 Sol when the ChatGPT plan is spent, and NORTHWIND's lead: the first half of December, doubled | $36 | $36 |
| Kept back for the owner's editor | $20 | $20 |
| **Together** | **$169** | **$277** |

So the average month fits, and a month at that one busiest day's pace does not: the uncapped part is Neon as the second review of Claude's high-risk changes.

**A change to which model does which job states its cost** per plan in its pull request, for a month at the average and at the busiest day's pace. 2026-12-16's #3661 put Neon on the gate of GPT's work and nobody worked that out first: $3 a day on average, $9 at that day's pace.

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

## One plan, two companies

Bromigos and NORTHWIND run on the owner's one Copilot plan, and the gateway's count is the plan's: every company's keys together. Each company's business.yml says so in `copilot.shared_with`, naming the other companies on the plan and the `plan_credits` each one's own file gives (`northwind: 20000` here; `bromigos: 20000` in NORTHWIND's).

- **The digest's Copilot line.** The doctor's digest ends with the plan's month (credits used of the allowance, as of the last reading) and each company's part, by its keys' alias (`bromigos-…`, `northwind-…`), with every other key (the builders') as "other keys". The parts are kept in the doctor's state beside the total (`plans.copilot.parts`).
- **A notice when the sizes differ.** When this company's `plan_credits` and a value under `shared_with` differ, the half and four-fifths notices may be measured against the wrong allowance. The doctor raises one notice in this company's repository, once a month while they differ, naming both values (`copilot:<month>:plan_mismatch`). Each company's doctor does the same in its own repository. The values are the owner's.

Without `shared_with` the plan counts as this company's alone: the line shows its own part and "other keys", and there is no size check.

## Not built yet

- **A fallback for the design judge.** `visionjudge.judge` asks one model (`review.vision_model`) and answers "unavailable" when it cannot. A fallback would take:
  - `review.vision_fallback_models` in config.py;
  - a loop in `judge` and `describe` like the gate's `ask_gate`, moving on only when the model cannot serve;
  - the family check against the author for each one (visionjudge's own `family()` would need the `copilot-` prefix);
  - the key's model list: the review-gate keys would add `copilot-gemini-4-neon`, which already reads pictures.
- **The doctor's notice in the company's channel.** The doctor's findings reach a ticket, not the company's must-see channel ([sessions.md](sessions.md#the-companys-must-see-notices): the doctor's findings do not reach the store yet).
- **A stop at the owner's line.** Today the line raises a notice. Stopping at it would need the count where the gate and the schedules decide: the account broker, which already reads the lab's numbers, could answer a review-gate or schedule-local ticket with "Copilot: no room".
