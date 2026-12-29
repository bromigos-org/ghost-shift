# One company's lead asks another's for a fact

Status: decided on 2026-12-22. The store's side is built and off: without `lead_questions` in the store's configuration (`{"companies": [two or more]}`) its routes answer `404` to those who could otherwise use them, and with it nothing crosses until an owner of the answering company says so. The lead's side is built (`lead/factasking.py`): it puts its own sheet in the store after each status feed, and asks nothing without `lead_questions` in its settings (`{"<company>": "<its name>"}`). A lead from before this one does not know that setting and does not start with it: the lab sets it only once every lead that gets it runs an image with `lead/factasking.py`. While the store has this off, the lead's sheet gets a `404` and is tried again six hours later. The owner's command comes next.

Companies on one system are walled from each other. Shared work still needs small facts from the other side: which engine version it runs, whether its fleet is on, how much it is running. Two person-run sessions asked each other. This gives the leads a way to do it, for facts alone.

## In short

- A lead asks for named facts from a fixed list. The answer is typed values: a commit, a time, a number, yes or no. **No free text crosses, in either direction.**
- Each company's lead keeps a small fact sheet in its own space in the session store. The store answers from it. No model reads a question, and the other lead is not woken.
- An owner of the answering company switches it on by signing in, for one asking company and chosen facts. Off by default. Nobody else can, and no file in the lab can.
- A question starts nothing, files nothing and asks nobody. Neither does an answer.
- Both companies keep their own record of every question and answer.

## Why no sentences

The first draft let the leads write short questions and answers in words. Review found what checks on words cannot do: a question can carry a customer's name or a plan out, an answer can carry an instruction in, and no code can tell. Typed values cannot do either. What it costs is real: a question that is not on the list cannot be asked this way.

For those, the store already [carries a fact between companies](sessions.md#carrying-a-fact-between-companies): a person who belongs to both asks through their own VECTOR, and the answer is posted in the other company. That stays as it is.

## The facts

| Fact | Fields | From the feed's |
| --- | --- | --- |
| `engine` | `commit` (40 hex), `taken_at` (time) | `engine` |
| `fleet` | `on` (yes or no), `tick_at` (time), `driver` (`heartbeat`, `schedule` or `event`) | `enabled`, `generated_at`, `driver` |
| `flow` | `started`, `merged`, `stuck` and `blocked`, each for today and seven days (0 to 9999) | `counts` |

Every value is one the lead already reads in its own company's status feed. Each may be "not known". Nothing here names a person, a customer, a ticket, a repository, an amount of money or an account. A new fact is a change to this table, to the store's closed list, and a new yes from each company that shares it.

## The path

```
lead B ── POST /v1/leads/facts ──────► store: B's fact sheet, in B's space
lead A ── POST /v1/leads/questions ──► store: A's record → is A allowed by B? → B's record → the answer
```

Both are on the writers' port, for the `lead` profile only. The store takes the company from the lead's token.

**The fact sheet** is `{"schema": 1, "read_at", "facts": {…}}`, replaced whole after each new feed. An unknown field, a wrong type or a text anywhere is `400`.

**A question** is `{"schema": 1, "key", "to", "facts": ["engine"], "origin"}`. `origin` is `{"kind": "owner", "direction": <id>}` for a founder's own message to A's lead that has no channel (never one VECTOR sent, by its account or for a person), or `{"kind": "card", "card": <id>}` for a ticket A's ghosts work on (never a channel's). It must exist in A's space. It stays in A's record and never crosses.

**The answer** comes in the same response: `{"id", "from", "read_at", "facts": {…}}`. A sheet older than two hours gives `stale` and its time, with no values.

## Who switches it on

`PUT /v1/t/{t}/lead-questions {schema, company, facts, was}` on the people's port, for a signed-in **owner of the answering company**. An empty list takes it back. `was` is the list that owner saw: when another owner changed it since, the answer is `409 changed` and nothing is.

- It is a row in that company's own space, under its row-level security. The asking company's token, its lead and its owners cannot write it.
- The writers' port has no such route, so no lead, ghost or tick can.
- A personal access token cannot, whatever its scopes: it is a script's.
- VECTOR cannot, in either form. Its own account signs in on the people's port like a person, so the store refuses that account here by what it is, whatever its role. It knows the account as it does for every act kept for a person: by the member row that names it (`seat`), in any company. Where no row does, it is any account; the lab that gives VECTOR one names it. A person's own VECTOR is refused by `via: vector`.
- No chart value can switch it on for a company. The lab's `lead_questions` names the companies that take part, and without it the whole feature is **off**.
- Each change is a row of that company's own, with who and when, for its owners to read. It is not a session event: members read those.

A person who is an owner of both companies can switch on both. That is their right in each, and the record shows it was the same person.

The person who runs the lab can change the store itself and read every company's rows. This design does not change that, and no design inside the store could.

## Two records, in order

As the carry does, each side is written in transactions of its own, under its own company's identity. No transaction ever sees both.

1. **A asks.** One transaction in A's space: write A's record, `asked`, with A's key, the facts and an id the store draws at random. If A has a record of that key already, the whole question must be the same (`to`, `facts` and `origin`), else `409`. One that is finished is answered as it stands.
2. **B gives.** One transaction in B's space, with B's company row locked: check the yes and the facts asked. If B already has this id, take its values; else check the day's cap, read the sheet and write B's record, `given`, with the values.
3. **A has it.** One transaction in A's space: turn `asked` into `given` with the values, or into `not_open`, `stale` or `cap`. Only `asked` can be turned, once. Then answer from A's record.

A's key never leaves A's space, and B sees only the random id. So neither can carry a message.

`given` in B's record means the values left B and A may have them. It is written before they leave and never changes. It makes no claim about arrival, because B cannot know it.

| If | Then |
| --- | --- |
| the store stops after step 1 or 2 | A's record is still `asked`. A's lead sends the same key again and it goes on from there with the same id. If the yes was taken back meanwhile, A gets `not_open`, and a `given` in B's record stays |
| the same key comes with another company, other facts or another origin, also after a refusal | `409` at step 1. B is not reached |
| a refused question is to be asked again | with a new key |
| two tries of one key run at once | the same id, so B gives once. The first to finish step 3 decides A's record, and both answer from it |
| the yes is taken back while a question runs | both take B's lock. If the yes went first, nothing leaves. If the question went first, its values were given before the yes was taken back and may arrive a moment after. B's record says `given`, which is true either way |

Not switched on, or a fact not in the yes: A gets `409 not_open` and only A has a record. B's space gets nothing from a company it did not allow.

At most 20 answers a day from one company to another, and at most 60 questions asked by one company, of every other together and refused ones too. There is no waiting state, so nothing can expire and two leads cannot fall into a conversation.

## What the asking lead may do with it

A model in A's lead may choose which facts to ask for, from the list, for a founder's question it is answering. Code then writes the sentence from the values: "Their engine is at `015e66c5`, taken 20 December 14:10 (their fact sheet, read 14:20)."

- That sentence goes to two places: A's record, and the reply to the founder who asked. A message in a channel is read by members, so the lead does not ask for one, and the store refuses such an `origin`. The reply there is the one it gives today for anything it cannot look up. It is in no prompt of triage, answering, unsticking, starting, grooming or filing.
- It is never a founder's decision, lifts no hold or `waits-on:`, and goes on no public repository.
- For A's own work (`origin: card`) the result stays in A's record, for its owners. The card's session gets nothing: members read it.

How it goes in the lead:

- **When.** An owner's own direction (not one his VECTOR gave for him) with no channel, that names exactly one company of the setting as a whole word, and that both of the usual readings found no work in. A message one of them could not read, or saw work in, keeps the reply it gets today. A message with work in it stays that work, as today.
- **Which facts.** The lab's own model picks from the three, or none. Anything else in its answer is none, and then the reply is the one it gives today.
- **One question.** The key comes from the direction and the company, so a retry, or the same message read again, is never a second one. It is asked beside the desk: the messages after it do not wait, and today's reply is there first, so a restart in the middle leaves that one.
- **A no is said as it is:** not open (with the command their owner would run), too old, or asked too often today. When the store cannot be reached the reply is today's: nothing is made up.
- The lead's log says that a question was asked, which facts and how it ended; never a value, the company or the message. The founder's message itself is recorded where every message to the lead is, before and apart from this; the other company's answer is in none of those places.

## The record

One table, `lead_question`, one row per side under that company's row-level security: the shared id, `out` or `in`, the other company, the facts asked, the values, the state, the times, and on A's side the origin. No row holds free text. It is for owners, who read theirs at `GET /v1/t/{t}/lead-questions`, newest first, 100 a page (`?page=2` and on while the answer has a `next`), with every change of the switch and whose it was. No session event is written on either side, because members read a company's events.

The three tables, `lead_question`, `lead_facts` and `lead_question_allow`, are the store's migration 125.

## What could go wrong

| If | Then |
| --- | --- |
| A's lead is taken over | it reads the facts B allowed, 20 times a day, on B's record. It can signal to B by which facts it asks for and when: a few bits a day, seen by nobody but B's owners |
| B's lead is taken over | it can put false numbers in its sheet. A shows them to its founder as B's word. It can also hide a message in them: a commit is 20 free bytes, and all fields together about 45, so under 1 KB a day at 20 questions, and only while the switch is on. That is enough for encoded words, for someone on A's side who knows to decode them. Nothing in A shows them as words |
| the store is taken over | it holds every company's records already |

## Proof before it is on

1. **Store:** the switch refused to a member, the other company's owner, every writer profile, VECTOR's own account with an owner's role, and `via: vector`, each in a test of its own; off, on, taken back; a fact outside the yes; each wrong type and any text in a sheet or question refused; a stale sheet.
2. **Two records:** a stop after step 1 and after step 2, then the same key, with the yes still on and taken back; the same key with another company, other facts or another origin, after an answer and after a refusal; two at once; the first try held after step 2 while the yes is taken back and a retry is refused, then let go; the cap under two at once; no finished record changes; A's key appears nowhere in B's space. Each both ways between the two companies.
3. **Walls:** each table unreadable and unwritable under the other company's identity, tested against a real Postgres as the store's other row-level tests are. A member finds nothing that says another company was asked, in events, sessions, cards or channels. A founder's private message that was answered leaves the event every such message leaves, without words, and it is the same with and without a question.
4. **Lead:** the values are in no prompt but the reply's own code; every start, triage, answer and filing path gives the same result with an answer present and without.
5. **The whole way:** two real lead processes and the store on a real Postgres, with stand-ins for the models and the broker: `sessions/tests/test_lead_questions_live.py`. Both ways: refused, allowed, a fact outside the yes, taken back; no words in the other company's rows, log or prompts; the day's 20; a question that hangs while the next message is answered.
6. **In the lab:** two test companies made for this and removed after. A sandbox or a personal space is refused on either side, and that is its own test. Then the real pair, after the other company's owner has switched it on.

## What the other company must switch on

Nothing in their repositories, their tracker or their configuration is touched from this side. They need:

1. **Their lead on an image that keeps the fact sheet.** Both leads take the image from one pin today, so it comes with the lab's normal roll. Until step 2 the sheet stays in their own space.
2. **One of their owners signs in and allows it**: this company, and which of `engine`, `fleet` and `flow`. A yes passed on by us does not count and cannot be entered.
3. **Only if they want to ask us:** an owner of ours does the same for them.

They take it back in the same place, with no step of ours.

## Decided on 2026-12-22

1. Typed facts only, as above. Questions in words stay with the carry, which needs a person.
2. All three facts are offered, and each owner chooses. `flow` tells the most about a company.
3. The switch is a `bromigos` command that an owner of the answering company runs signed in.
