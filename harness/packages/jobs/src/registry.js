// The ghost jobs: what each one does, who may play it, which models it runs on and what it may touch.
//
// This file is data. It imports nothing from any host program, so the fleet engine, the OpenCode
// adapter and any later adapter read the same list. Written from our own reports ("Own coding harness
// strategy", "Local first routing and bursting"); the first rung of each chain follows the local-first
// jobs table, the rest follows the strategy's chains.
//
// A rung is a role name ("chatgpt-main", "local"), or "CC:<model>" for a job that runs as a child of the
// unmodified Claude Code program on a Claude plan sign-in (never through the gateway). A role names what a
// model is for, never a model or route of anyone's own: the `models` map in the plugin config says which of
// your models plays each role (`{ "local": "qwen3:8b", "chatgpt-main": "chatgpt-main" }`). A role with no
// entry is asked for by its own name, so a gateway that serves the role names needs no map.
//
// The roles: local, local-coder (your own models, on no plan); chatgpt-main, chatgpt-previous, chatgpt-deep,
// chatgpt-small (a ChatGPT plan); copilot-gpt-main, copilot-gpt-deep, copilot-gpt-small, copilot-claude-main,
// copilot-claude-deep, copilot-claude-alt, copilot-claude-small, copilot-gemini (a Copilot plan).
//
// `strict`: at the end of its chain the job reports "unavailable" instead of dropping to a weaker family
// or to the lab model. `firstPass`: a lab pass that may only reject or pre-sort; it never decides alone.

// Your own models: short structured answers, and coding with thinking on.
export const LAB_CODING = "local-coder"
export const LAB_SHORT = "local"

export const ROLES = [
  LAB_SHORT,
  LAB_CODING,
  "chatgpt-main",
  "chatgpt-previous",
  "chatgpt-deep",
  "chatgpt-small",
  "copilot-gpt-main",
  "copilot-gpt-deep",
  "copilot-gpt-small",
  "copilot-claude-main",
  "copilot-claude-deep",
  "copilot-claude-alt",
  "copilot-claude-small",
  "copilot-gemini",
]

// Tool policies, in host-neutral words. Adapters translate them into their host's permission rules.
//   files:  none | plans | notes | docs | changelog | worktree | all
//   shell:  none | search | run | full
//   web:    whether web search and fetch are allowed
//   delegate: whether the job may hand work to other jobs (only the Lead; children are depth 1)
//   tickets: whether it may file or label tickets
export const POLICIES = {
  lead: { files: "none", shell: "search", web: true, delegate: true, tickets: true },
  readOnly: { files: "none", shell: "search", web: false, delegate: false, tickets: false },
  readOnlyWeb: { files: "none", shell: "search", web: true, delegate: false, tickets: false },
  readOnlyRun: { files: "none", shell: "run", web: false, delegate: false, tickets: false },
  plans: { files: "plans", shell: "search", web: false, delegate: false, tickets: false },
  notes: { files: "notes", shell: "search", web: false, delegate: false, tickets: false },
  docs: { files: "docs", shell: "search", web: true, delegate: false, tickets: false },
  changelog: { files: "changelog", shell: "search", web: false, delegate: false, tickets: false },
  worktree: { files: "worktree", shell: "full", web: false, delegate: false, tickets: false },
  tester: { files: "worktree", shell: "full", web: false, delegate: false, tickets: false, productCode: false },
  triage: { files: "none", shell: "none", web: false, delegate: false, tickets: true },
}

// Path globs a files policy covers; "worktree" and "all" mean every path in the session's checkout.
export const FILE_SCOPES = {
  plans: ["**/plans/**", "**/*.plan.md", "PLAN.md"],
  notes: ["**/notes/**", "**/briefs/**", "**/decisions/**", "HANDOFF*.md"],
  docs: ["**/*.md", "**/*.mdx", "docs/**", "site/**", "manual/**"],
  changelog: ["CHANGELOG*", "**/CHANGELOG*", "**/package.json", "**/Cargo.toml", "**/pyproject.toml", "VERSION"],
}

const job = (id, name, fields) => ({ id, name, character: null, strict: false, firstPass: null, ...fields })

// The Builder has three lanes; `@builder` means the standard lane.
export const BUILDER_LANES = {
  quick: [LAB_CODING, LAB_SHORT, "chatgpt-small", "copilot-gpt-main"],
  standard: ["chatgpt-main", "CC:opus-5.5", "copilot-claude-main", "copilot-gpt-main"],
  deep: ["CC:opus-5.5", "chatgpt-deep"],
}

export const JOBS = [
  job("lead", "Lead", {
    purpose: "Talks with the person, sizes the work, writes briefs, delegates one goal per job, steers and stops jobs, files tickets. Writes no code.",
    chain: ["chatgpt-main", "chatgpt-previous", LAB_SHORT],
    policy: "lead",
    when: "Every session; the seat the person talks to.",
    primary: true,
  }),
  job("planner", "Planner", {
    purpose: "Turns heavy work into a contract: who is affected, what is true now, what must become true, and an exact check for each row.",
    chain: ["CC:opus-5.5", "CC:fable-5.2", "copilot-claude-deep"],
    strict: true,
    policy: "plans",
    when: "Heavy tickets and size-check splits; quick tickets skip planning.",
  }),
  job("plan-reviewer", "Plan Reviewer", {
    purpose: "Blocks a plan only on verified gaps: a missing reference, a row with no starting point or no exact check.",
    chain: ["chatgpt-deep", "copilot-gpt-deep"],
    firstPass: { model: LAB_SHORT, may: "reject" },
    strict: true,
    otherFamilyThan: "planner",
    policy: "readOnly",
    when: "After every heavy plan, before any build starts.",
  }),
  job("architect", "Architect", {
    purpose: "Settles hard design and debugging decisions and answers an ESCALATE.",
    chain: ["chatgpt-deep", "CC:opus-5.5", "copilot-claude-alt"],
    strict: true,
    policy: "readOnly",
    when: "When a Builder escalates, or on the Lead's call.",
  }),
  job("scout", "Scout", {
    purpose: "Fast search inside our own code: where things are and what calls what. Short answers with paths.",
    chain: [LAB_SHORT, "chatgpt-small", "copilot-gpt-small", "copilot-claude-small"],
    policy: "readOnly",
    when: "Start of almost every job; many run at once.",
  }),
  job("researcher", "Researcher", {
    purpose: "Outside knowledge: library docs, other projects' code and the web, with pinned links.",
    chain: [LAB_SHORT, "chatgpt-small", "chatgpt-main"],
    policy: "readOnlyWeb",
    when: "Unfamiliar libraries, reference projects, how others do something.",
  }),
  job("builder", "Builder", {
    purpose: "Writes the code for one goal in its own worktree. Never pushes or merges.",
    chain: BUILDER_LANES.standard,
    lanes: BUILDER_LANES,
    policy: "worktree",
    when: "All implementation work: quick, standard or deep lane.",
  }),
  job("designer", "Designer", {
    purpose: "Screens, icons and motion to the approved design, with before and after renders.",
    chain: ["CC:opus-5.5", "chatgpt-main", "copilot-gemini"],
    policy: "worktree",
    when: "UI tickets.",
  }),
  job("writer", "Writer", {
    purpose: "Docs, manual and site pages kept current with every feature.",
    chain: [LAB_CODING, "CC:opus-5.5", "chatgpt-main", "copilot-claude-main"],
    frontierFor: "public pages, canon and lore",
    policy: "docs",
    when: "Every feature that changes what a user sees; doc audits.",
  }),
  job("tester", "Tester", {
    purpose: "Runs the contract's checks for real and returns evidence for every pass. Writes tests and reports, never product code.",
    chain: [LAB_SHORT, "chatgpt-main", "copilot-gpt-main"],
    policy: "tester",
    when: "After a Builder finishes, before review.",
  }),
  job("reviewer", "Reviewer", {
    purpose: "Gate review: approves unless a contract line fails, citing evidence; rejects faked or overfit tests.",
    chain: ["chatgpt-main", "copilot-gpt-main"],
    byWriterFamily: {
      claude: ["chatgpt-main", "copilot-gpt-main"],
      gpt: ["CC:opus-5.5", "copilot-claude-deep"],
      open: ["CC:opus-5.5", "copilot-claude-deep"],
    },
    firstPass: { model: LAB_SHORT, may: "reject" },
    strict: true,
    policy: "readOnlyRun",
    when: "Every change, at most two rounds, then the Lead.",
  }),
  job("risk-reviewer", "Risk Reviewer", {
    purpose: "Second review on payments, sign-in, data deletion and other wide-impact paths.",
    chain: ["CC:opus-5.5", "chatgpt-deep"],
    strict: true,
    policy: "readOnly",
    when: "High-risk paths only.",
  }),
  job("verifier", "Verifier", {
    purpose: "Claim receipts: matches 'tests pass' or 'done' against the commands that actually ran.",
    chain: [LAB_SHORT, "chatgpt-small"],
    policy: "readOnly",
    when: "After every answer that claims success.",
  }),
  job("judge", "Design Judge", {
    purpose: "Scores renders against the approved design, never with the model that made them.",
    chain: ["chatgpt-deep", "copilot-gemini", "copilot-claude-deep"],
    strict: true,
    policy: "readOnly",
    when: "Every UI change before merge.",
  }),
  job("ci-doctor", "CI Doctor", {
    purpose: "Red builds, flaky tests and broken dependencies, one fix at a time.",
    chain: [LAB_SHORT, "chatgpt-main", "CC:opus-5.5"],
    policy: "worktree",
    when: "On a CI failure.",
  }),
  job("security", "Security", {
    purpose: "Leaked secrets, odd outbound traffic, risky dependencies and per-job access.",
    chain: ["chatgpt-main", "CC:opus-5.5"],
    firstPass: { model: LAB_SHORT, may: "presort" },
    strict: true,
    policy: "readOnlyRun",
    when: "Dependency changes, new outbound hosts, a schedule.",
  }),
  job("archivist", "Archivist", {
    purpose: "Handoff briefs, decision records, session export briefs and notes kept current.",
    chain: [LAB_SHORT, "chatgpt-small"],
    policy: "notes",
    when: "End of every session; on switch, handoff or export.",
  }),
  job("triage", "Triage", {
    purpose: "Sorts new tickets: priority, duplicates, vague ones sent back.",
    chain: [LAB_SHORT, LAB_CODING, "chatgpt-main"],
    policy: "triage",
    when: "Every new ticket.",
  }),
  job("ops", "Ops", {
    purpose: "Lab changes through the infrastructure repository, applied only from merged config.",
    chain: [LAB_SHORT, "CC:opus-5.5", "chatgpt-main"],
    frontierFor: "any change to the lab's config",
    policy: "worktree",
    when: "Fleet only.",
  }),
  job("release", "Release", {
    purpose: "Changelogs, release notes and version rules.",
    chain: [LAB_SHORT, "chatgpt-main"],
    policy: "changelog",
    when: "On release.",
  }),
  job("analyst", "Analyst", {
    purpose: "Plan headroom, cost, routing doctor, keep-or-revert calls after a change.",
    chain: [LAB_SHORT, "chatgpt-main"],
    policy: "readOnly",
    when: "On a schedule, and on doctor.",
  }),
]

export const JOB_IDS = JOBS.map((entry) => entry.id)

export function getJob(id) {
  return JOBS.find((entry) => entry.id === id)
}

// The chain a job runs on for one call: a Builder lane, or a Reviewer chosen against the writer's family.
export function chainFor(id, { lane, writerFamily } = {}) {
  const entry = getJob(id)
  if (!entry) throw new Error(`unknown job: ${id}`)
  if (lane) {
    if (!entry.lanes) throw new Error(`${entry.name} has no lanes`)
    if (!entry.lanes[lane]) throw new Error(`${entry.name} has no lane "${lane}" (lanes: ${Object.keys(entry.lanes).join(", ")})`)
    return entry.lanes[lane]
  }
  if (writerFamily && entry.byWriterFamily) return entry.byWriterFamily[writerFamily] ?? entry.chain
  return entry.chain
}

// Checks the registry's own rules; returns a list of problems (empty when sound).
export function validateRegistry(jobs = JOBS) {
  const problems = []
  const seen = new Set()
  for (const entry of jobs) {
    if (seen.has(entry.id)) problems.push(`${entry.id}: listed twice`)
    seen.add(entry.id)
    if (!/^[a-z][a-z-]*$/.test(entry.id)) problems.push(`${entry.id}: job ids are lower-case words joined by hyphens`)
    if (!POLICIES[entry.policy]) problems.push(`${entry.id}: unknown policy ${entry.policy}`)
    if (!Array.isArray(entry.chain) || entry.chain.length === 0) problems.push(`${entry.id}: empty chain`)
    if (entry.character !== null && typeof entry.character !== "string") problems.push(`${entry.id}: character is a name or null`)
    const chains = [entry.chain, ...Object.values(entry.lanes ?? {}), ...Object.values(entry.byWriterFamily ?? {})]
    for (const chain of chains) {
      for (const rung of chain ?? []) {
        if (typeof rung !== "string" || !rung.trim()) problems.push(`${entry.id}: blank rung`)
        else if (!rung.startsWith("CC:") && !ROLES.includes(rung)) problems.push(`${entry.id}: ${rung} is not a role name`)
      }
      // A strict job never ends on the lab model: it stops "unavailable" instead.
      if (entry.strict && [LAB_SHORT, LAB_CODING].includes(chain?.at(-1))) problems.push(`${entry.id}: strict chain ends on a lab model`)
    }
    if (POLICIES[entry.policy]?.delegate && !entry.primary) problems.push(`${entry.id}: only the Lead may delegate (depth 1)`)
  }
  return problems
}
