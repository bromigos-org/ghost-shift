# The paid Gemini API

Google's Gemini 4 models (Carbon, Neon and Hydrogen) and Gemini 3.5 Flash-Lite, through the **Gemini API on Bromigos's own Google Cloud project, on the paid tier**, behind the lab's model gateway (the lab's `helm/litellm-wrapper`, `geminiPaid`; the lab's `docs/ai-model-stack.md`, "Gemini on the paid API").

Built switched off on 2026-12-16, when the owner's answer on spending was "not now"; **on** since later that day, when he stored the key (`bromigos connect token`, ending zIXw) and kept the $100 cap ([Turning it on](#turning-it-on)).

## Why the paid API, and never a personal sign-in

- **Paid terms.** On the paid tier Google does not use prompts or answers to improve its products. The pricing page says "Content not used to improve our products" for every paid model; the free tier of Hydrogen and Flash-Lite says it is. Company code goes only through the paid key.
- **No personal sign-in.** Google's Gemini sign-in pilot (2026-12-09) is for personal accounts in listed apps, under unpaid terms, and Google says not to send company code through it. Unofficial bridges that reuse a personal sign-in get accounts banned. Nothing in the engine or the lab signs in to Google as a person for model calls.

## The models and their roles

Prices are Google's paid tier, in dollars per million tokens, read 2026-12-16 from aistudio.google.com/docs/pricing. Each takes 1M tokens of input.

| Route | Input, output (cached input) | Role in the engine | Role in `ghost` |
|---|---|---|---|
| `gemini-4-carbon` | 4.00, 20.00 (0.20) | **The deep reviewer.** The gate's fallback after both plans' reviewers and before the lab's own (`review.gate_fallback_models`) | `gemini-deep`: plan, risk and design reviews, a third family |
| `gemini-4-neon` | 3.00, 15.00 (0.15) | None since 2026-12-23. Bromigos's Lead reads with it when the plans are used up ([lead.md](lead.md)) | `gemini-main`: the reviewer of any writer's change |
| `gemini-4-neon-second` | 3.00, 15.00 (0.15) | **The third reviewer family**, the same model on a route of the review gate's own, with $6 of Neon's $30 a month. The second reviewer's last model (`review.second_models`) and the design judge's (`review.vision_fallback_models`); it reads pictures. Until 2026-12-23 both shared the route above, and the gate was using up what the Lead reads the owner's messages with | none |
| `gemini-4-hydrogen` | 1.50, 7.50 (0.075) | **The long-context reader.** A frontier scheduled job's last gateway model before the lab's (`schedule_local.gateway_fallback_models`): 1M tokens of input, where the Copilot fallback takes 128k and the ChatGPT plan's model 272k | `gemini-long`: the Researcher on large inputs |
| `gemini-3.5-flash-lite` | 0.30, 2.50 (0.03) | None yet: bulk and background work stay on the lab's own models | `gemini-small`: fast background jobs (scout, verifier, archivist, triage) after the lab and the plans |

Why these:
- **A third family.** Every change is reviewed by another family than its writer. With only Claude and GPT writing and reviewing, a ChatGPT-plan outage left GPT-written changes waiting on the Copilot plan. Gemini reviews and never writes (`verdict.REVIEW_FAMILIES`), so it is never its own reviewer.
- **After the plans, never first.** The subscriptions are paid whether they are used or not; the API is paid by the token. Every list names a Gemini route after the plans' models, and `config.py` refuses one as any first model (`review.gate_model`, `review.vision_model`, `agent_model`, `work_gpt.model`, `work_local.model`, `schedule_local.*`) and as any writer. One case goes before the ChatGPT plan (2026-12-22): a change both Claude and GPT wrote asks the Copilot route with a budget a day, then Carbon, so neither judges its own work while Gemini can ([how-it-works.md](how-it-works.md), "Reviewed by another family"). Carbon's own budget below is still the most it can cost.
- **Carbon for depth, Neon for breadth.** Carbon is Google's strongest model, so it takes the gate, which decides. Neon is cheaper and reads pictures, so it takes the second review and the judge.
- **Hydrogen for size.** At half Neon's price with the same 1M context, it suits long inputs.
- **Flash-Lite stays off the engine's lists.** The lab's own models are free and come first ([lab-infra-first](how-it-works.md)). Flash-Lite is a paid rung for ghost's quick jobs when the lab cannot serve.

## The switch

`gemini.on` in business.yml is the engine's one switch. With `false`, or with no `gemini` block, the configuration takes every paid Gemini route out of every list, so nothing asks one (`agentlib/geminiapi.py` `usable`).

The lab has its own: `geminiPaid.enabled`. Off, the proxy holds no key, and no gateway key lists a paid route. Both are off today.

## The key

The key lives in Vault at `fleet/admin/bromigos-gemini_api`, field `token`, which is the company's own path. The owner pastes it once, hidden, with:

    bromigos connect token --company bromigos --name gemini_api --no-wait

The lab's connections receiver writes it there and nowhere else, and answers with its last four characters. No broker reads this connection, so the command does not wait for a row. The gateway reads the key, through ESO, only while its switch is on. Nothing ever asks for the key in a chat, a ticket or a file.

## The cap

`gemini.monthly_cap_usd` is the owner's hard monthly cap in dollars. It is $100 here, and the lab's `geminiPaid.monthlyCapUsd` holds the same number. The cap is held three times:

1. **At the gateway: the hard stop at 90%.** Each paid route has a monthly budget (LiteLLM's deployment budgets), and the four add up to `fallback_pct` (90%) of the cap: Carbon $30, Neon $30, Hydrogen $20, Flash-Lite $10. A route past its budget is left out ("No deployments available - crossed budget"), and the caller asks its next model at once (`geminiapi.refusal`, in the gate, the judge and the schedules). The last 10% absorbs calls already in flight.
2. **In the shift doctor: the notices.** The `gemini_budget` check reads the lab's `gemini_usd_month` (the gateway's spend at the prices its routes carry, since 00:00 UTC on the first, by route and key). It files a ticket for a person once per month at `warn_pct` (75%), at `fallback_pct` (90%) and at the cap. It also files one for any spend while `gemini.on` is false.
3. **At Google: the backstop.** The project's own monthly spend cap in AI Studio is set to the same value. Google marks it experimental and says it may run about 10 minutes late. Google also caps the billing account's tier (Tier 1: $250).

The gateway's counters live in litellm-redis. A counter lost to eviction or a restart starts that route's month again, which is why Google's cap stays set.

## Turning it on

The owner, once:

1. **Make the key.** In AI Studio (aistudio.google.com), on Bromigos's Google Cloud project, open Projects and press "Set up billing" with Bromigos's billing account. Then open API keys and press "Create API key" in that project. Its Plan column must say Paid.
2. **Set Google's cap.** Open Spend, press "Edit spend cap" and set the monthly spend cap to the cap ($100 unless he picks another).
3. **Paste the key.** Run `bromigos connect token --company bromigos --name gemini_api --no-wait`.
4. **Flip both switches in one change.** In this file set `gemini.on: true`. In the lab set `geminiPaid.enabled: true` and the proxy's pod annotation `bromigos.org/gemini-paid: "on"`. A different cap also changes `gemini.monthly_cap_usd` here, and in the lab `geminiPaid.monthlyCapUsd` and the four routes' `max_budget` (the lab's tests hold their sum to 90% of the cap).

Bromigos's gateway keys get the routes: the review gate (Carbon, Neon), the schedules (Hydrogen), VECTOR's and the builders' (all four) and the owner's own ghost (all four). NORTHWIND's keys join only on the owner's word, because the project bills Bromigos.
