# The gate's approvals after Dec 25, 2026: what was measured, and what was dropped

On Dec 25 the ChatGPT plan came back. GPT-6.3 Astra, the gate, then approved 8% of the ghosts' changes instead of 44% (Dec 19–22). The Reviews ledger showed 27 of 339 approvals, against 152 of 344 before. This page records the study of Dec 26, so that nobody runs it again: what was asked, what was tried, the numbers, and why each idea was dropped. It changed nothing in the engine. prompts/review.md, review-rules.yml, scripts/review.py and scripts/agentlib/verdict.py stay as they were.

## What changed: the review, not the mix and not our input

- **Like for like.** Every group in the ledger fell: by round, by size, by "refused before or not", and on a ticket's first look (35% → 10%). Today's mix, scored at Dec 19–22's rates, would have given 43% approvals; the real figure was 8%.
- **The same commits, asked again.** The gate's own prompt was built with `review.build_prompt` from the ticket, the diff and the decision records, with no fix-round history.
  - 10 changes approved on Dec 19–22: 3 approved with today's engine, 2 of 8 with the engine of Dec 22 (16af6ba1).
  - 10 refused on Dec 26: 0 approved with either engine. Both engines gave the same verdict in 18 of 18 pairs.
  - 8 of today's live approvals: 3 approved. The replay is stricter than the live gate, but it is equally strict for both days.
- **The gateway.** The route and LiteLLM's version were unchanged. Neither the route nor review.py asks for a reasoning effort, so the gate thinks a median of about 38 tokens.
- **What holds a refusal.** 35 of the refusals of Dec 26 were read against the code.
  - By change: 5 real faults that would have bitten, 12 no change in the ticket could satisfy, 17 real but minor, 1 wrong.
  - By point: of the 103 points that held, 82 were minor by the rubric's own words. GPT classed them `serious / done_when_not_met` with a `path:line`.
  - The code did what the rubric says. The model's classing changed.
- **Second rounds.** 27 points carried over from an earlier round ([prior]): 1 still unfixed, 12 fixed in part, 7 asking more than the first round did, 7 that could not be fixed, 0 fixed but repeated. In 8 of 19 the writer's note argued back and was right.

## What was tried, and why each was dropped

The bar for every idea: the 5 real faults still held, at least 17 of 19 planted faults still caught, and clearly more approvals. The 19 planted faults come from the low-risk bench of Dec 24, 30 low-risk merged changes: wrong condition, missing case, broken caller, lost lines, weakened test, wrong default. The gate caught 17 of them at its default effort.

| Idea | Approvals among the 35 | Real faults held (of 5) | Planted held / caught (of 19) | Why dropped |
|---|---|---|---|---|
| Today's rule | 0–1 | 5 | 18 / 17 | the baseline |
| More effort (high; max on part of the set) | 0 of 14 measured | 5 | 18 caught at high | gave no approvals back |
| GPT-6.2 Sol as the gate | 0 | 4 + 1 no answer | 17 caught | as strict as Astra, fewer approvals |
| verdict.py: `done_when_not_met` holds only with a word-for-word contract quote | 9 | 5 | 15 caught | let a planted flipped condition and lost lines through |
| The same, or how_bad ≥ 8 | 7 | 5 | 16 caught | lost a planted fault; score thresholds trade faults for approvals |
| prompts/review.md, two candidates (quote + effect for done-when, a home for wrong results, the writer's note, the narrowing, risk high) | 0 of 10 | 5 | 16 caught | GPT moved its points between classes and stayed serious; the class wording is not followed |
| A second small question per point ("show the input and what goes wrong, or the contract line") | 7 | 5 | 16 / 15 | let two planted weakened tests through: a weakened test has nothing to show |
| The same, with points on tests, stand-ins, decision records, owners and credentials never asked | 0 | 5 | 17 / 17 | every one of the 7 approvals had such a point; written down before it was computed |

The repair is on the writing side, not the review:
- a writer's contract that leaves part of the ticket out gets that part built, or says why not;
- a ticket whose Done-when needs a protected file, the live lab or the owner, sent to a person at the start;
- writers that fix the whole class a finding names, not its one example.

The lists of the 12 unfixable changes and the 12 half-fixed points went to the ticket and writer side on Dec 26. The readers had put the narrowed contracts down to VECTOR's narrowing. That did not hold up when it was counted over all 321 refusals: in all 41 tickets whose contract was narrower than the ticket, the narrower contract was the writer's own, and none came from VECTOR's narrowing.

## Later review rounds (measured the same day, both dropped)

Every later round reads the whole change again. Since the plan came back, a review counted about 23k plan tokens whatever its round (round 1: 34.3k input, round 2: 33.6k, round 3: 35.5k), 34% of it cached: the rubric and the decision records. A ticket had about two reviews.

- **Ticket and contract before the diff, so a later round reads them from cache.** This would save at most about 0.5M plan tokens a day: ticket plus contract is about 1.2k tokens, over about 400 later-round reviews a day. It also cannot work by order alone. Every block after the stable prefix carries a data tag that is random per prompt (`prompts.new_tag()`), so nothing after the rubric is ever the same twice. A tag kept across a ticket's rounds would let one that leaked into a reason fake a block end next round. Dropped.
- **A later round reads only the fix's delta and the files it touched.** Measured from the run bundles of 32 later-round refusals of Dec 26:
  - points with no round tag: 28 in the delta and 40 on files of the change the fix did not touch;
  - [new]: 7 in the delta, 3 citing no file;
  - [prior]: 12 in the delta, 1 outside it.

  The points outside the delta are round-1 territory. Only 5 of the 32 refusals rest on them alone. But a second full look catches what round 1 missed: planted brodec#1427, an assertion dropped from a test the change itself added, was only flagged in one look and caught in two others (Astra at high effort, and GPT-6.2 Sol). A delta-only round gives up that second chance. Dropped.

## Where the sets are

On the workstation, under /srv/build/ui-1217/forge-f2/tools/:

- `gptdrop/`: the like-for-like counts (`strata.py`), the replays (`replay_gate.py`, `replays.jsonl.*`) and the candidates (`candidates.py`).
  - `eye/`: the 35 refusals with their diffs and contracts.
  - `prior/`: the 19 second-round cases.
  - `second/`: the second question (`ask_second.py`, `points.json`, `answers*.jsonl`, `labels.txt`: the readers' labels per point).
- `lowrisk/`: the low-risk bench of Dec 24 (`jobs.json`, the 19 planted faults' cases, `plant.py`).
- `gptdrop/set_fresh20.json` and `gptdrop/fresh_expected.json`: a frozen set of 20 low-risk changes that no model has seen. 10 carry a planted fault of a kind not in the 19 (dropped result, swallowed error, early return, flipped flag). Their expected answers were written down before anything ran. It is kept unseen for the next candidate that clears the screen. Use it once, against today's rule, with no tuning after it.

Plan tokens used: about 7.6 million of the ChatGPT plan.
