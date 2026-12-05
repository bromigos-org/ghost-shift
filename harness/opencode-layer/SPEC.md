# Our layer for OpenCode: behaviour specification

**What this is.** It specifies a layer that makes one unattended coding run on an open model more reliable. The layer runs inside OpenCode, one ticket per run, in a sandbox, headless.

**Where the ideas come from.** They come from the project oh-my-openagent by Yeongyu Kim, which is under the Sustainable Use License. This document describes **observable effects only**, in our own words. It contains no code, no prompt text and no names taken from that project. The implementation is written from this document alone. Its messages to the model are our own wording.

**What every behaviour may and may not do:**
- It never makes a network call of its own.
- It never commits, pushes, opens a pull request or asks a person.
- It never starts another model, and writes nothing outside the working tree except under the run's home directory.
- Each behaviour can be switched off on its own; all are on by default.
- Each one's limits are counted per run, and a limit reached is said once in the run's output.

## List A: built for column F

**A1. Keep going while the model's own task list has open items.**
- **When:** the run goes idle, meaning the model has stopped and is waiting, while the model's own to-do list still has items not marked done.
- **What the model is told:** a short message saying which items are still open, and that it should continue with them or mark them done or dropped with a reason.
- **Limits:**
  - At most 5 such messages per run.
  - It stops after 3 idles in a row in which nothing changed: no item changed state and no tool was used. After that the run is allowed to end.
  - Never while a tool call is in progress.

**A2. Recovery after a failed edit or an unreadable tool call.**
- **When:** a file edit, write or patch fails, for example because the text to replace was not found or matched more than once; or a tool call's arguments could not be parsed.
- **What the model is told,** next to the failure:
  - for an edit: read the file again and use its current text exactly;
  - for bad arguments: re-send the call with valid arguments, saying which part was wrong when that is known.
- **Limit:** the note is added at most once per consecutive failure of the same file or tool. A repeated identical failure gets a shorter reminder.

**A3. Read before overwriting.**
- **When:** the model asks to overwrite an existing file whole, and in this run it has not read that file since the file last changed.
- **Effect:** the write is refused, and the model is told to read the file first.
- **Not refused:**
  - creating a new file;
  - editing by replacement, which is already checked by A2;
  - a file the model itself wrote last in this run.

**A4. Caps on tool output.**
- **When:** a tool's output is larger than its cap.
- **Effect:** the output is shortened to its beginning and its end, with one line in between saying how much was left out and how to see more (narrow the search, read a range).
- **Limits:** caps by tool type, in characters: search and listing tools lowest, shell and file reads higher. No output is ever silently dropped.

**A5. A check on the comments just added.**
- **When:** an edit or write adds comment lines.
- **Effect:** if the new comments narrate the change instead of explaining the code, the model is asked once to remove or rewrite them. Narrating means saying what was changed or added, or restating the line below in words.
- **Limits:** once per file per edit; never blocks the edit. Licence headers, docstrings on new public functions and lines marked for linters are left alone.

**A6. Diagnostics after an edit.**
- **When:** a source file is edited and the project has a fast local checker for that file type.
- **Examples of checkers:** a syntax check for Python; a syntax check for JavaScript; the project's own type checker for TypeScript, only if it is already installed in the project.
- **Effect:** the first few errors are added next to the edit's result.
- **Limits:**
  - A hard time limit per check.
  - Nothing is installed, and no network is used.
  - With no checker present, nothing happens.
  - The same unchanged error list is not repeated.

## List B: the rest of what makes that project good on open models

| What it does, in our words | Our verdict |
|---|---|
| A lead agent that plans and hands parts of the work to specialist agents (searching the code, reading outside documentation, planning, criticising a plan, consulting a stronger model), each routed to a model chosen per kind of work | **Duplicates our engine.** The planner, the lead and the review by another family do this across runs. Inside one ghost it would call frontier models from the sandbox. |
| Background tasks: helper sessions started in parallel, whose results are collected later | **Duplicates our engine** for separate tickets. Inside one ghost: maybe later, for a parallel code search on the same model only. |
| A planner that interviews the user before work starts | **Duplicates our engine,** and can't work unattended: tickets arrive decided. |
| A review of the agent's own plan or work by another model before it finishes | **Duplicates our engine:** the gate and the second review. |
| Automatic commits after each step of a plan | **Left out.** Our engine publishes from a separate job. |
| Recovery when the context window is exceeded: drop repeats, shorten the largest outputs, summarise, retry | **Worth having inside one ghost.** Next after A1 to A6. |
| Compacting the conversation early, before the window is full, keeping the task list | **Worth having inside one ghost** (open models have smaller windows). |
| Showing the nearest project instruction file (agents or rules file) when a file in that folder is first touched | **Worth having inside one ghost.** |
| Reads that tag each line, so an edit can say exactly which lines it replaces and is refused if they changed | **Worth having inside one ghost.** A later, stronger version of A2 and A3. |
| A non-interactive environment for git and pagers | **Already done by our engine** (the job's environment). |
| Warning when the model reads a file through the shell instead of the read tool | **Worth having** (small). |
| Remote search services, outside documentation services, a browser, desktop control | **Left out:** network and hosts beyond our sandbox's rules. |
| Notifications, telemetry, self-update, sign-in | **Left out** by our rules. |
