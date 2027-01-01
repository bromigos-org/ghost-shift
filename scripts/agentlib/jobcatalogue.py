"""The catalogue of scheduled-job templates (docs/schedules.md, "The template
catalogue"): every ready job in `templates/schedules/` a company can switch
on, with what it does, when it runs, what it reads, what it writes, how long
its words may be, and which of the business's own jobs (`schedules/`) it
matches.

Read from the template files themselves, through the schedule loader
(agentlib/schedules.py `parse`), so the catalogue never says something the
file does not: a template that would not load as a job is an error here, as
it would be once copied into `schedules/`. The loader refuses keys it does
not know, so nothing in the catalogue is a front matter key of its own:

- `outputs` come from what the loader read: a digest (every kind but
  `highlights`), the job's page (`page: true`), tickets (`may_file` above 0:
  GitHub issues, or the tracker's items with `file_to: tracker`), or the
  Progress screen's highlights (`kind: highlights`).
- `words` is the answer's limit as the prompt states it ("Under 300 words",
  "in under 200 words"), and `page_words` the limit on its `## For the page`
  section ("at most 120 words"); 0 where the prompt states none.
- `job` is the business's job made from the template (its `template:` names
  it), else the job of the same id; '' when it has none.

Standard library only; it decides nothing and starts nothing (switching a
template on is a later step).
"""

from __future__ import annotations

import dataclasses
import os
import re

from . import schedules

__all__ = ["Entry", "load", "entry", "outputs_of", "word_limits", "matching_job", "TEMPLATES_DIR", "JOBS_DIR"]

TEMPLATES_DIR = os.path.join("templates", "schedules")
JOBS_DIR = "schedules"

# "Under 300 words." / "Otherwise write, in under 300 words:"
_ANSWER_WORDS = re.compile(r"\b[Uu]nder ([1-9][0-9]{0,4}) words\b")
# "End your answer with a section headed exactly `## For the page`, at most 120 words:"
_PAGE_WORDS = re.compile(r"## For the page`?,? at most ([1-9][0-9]{0,4}) words\b")


@dataclasses.dataclass(frozen=True)
class Entry:
    id: str
    name: str
    purpose: str
    category: str
    when: str
    tools: tuple[str, ...]
    model: str
    may_file: int
    outputs: tuple[str, ...]
    words: int
    page_words: int
    job: str
    # How `job` was matched: "template" (the job's `template:` names it),
    # "id" (the job has the template's id) or '' (no job).
    job_by: str


def outputs_of(job: schedules.Schedule) -> tuple[str, ...]:
    """What a run of the job writes, in the order a person meets it."""
    out = ["highlights"] if job.kind == "highlights" else ["digest"]
    if job.page:
        out.append("page")
    if job.may_file > 0:
        out.append("tracker-items" if job.file_to == "tracker" else "tickets")
    return tuple(out)


def word_limits(prompt: str) -> tuple[int, int]:
    """(the answer's word limit, its page section's word limit) as the
    prompt states them; 0 for one it does not state."""
    page = _PAGE_WORDS.search(prompt)
    # The page section's own limit is never the answer's.
    rest = _PAGE_WORDS.sub("", prompt)
    answer = _ANSWER_WORDS.search(rest)
    return (int(answer.group(1)) if answer else 0, int(page.group(1)) if page else 0)


def matching_job(template_id: str, jobs: list) -> tuple[str, str]:
    """(the business's job the template matches, how it matched): the job
    made from it first, then the job of the same id; ('', '') for none."""
    made = sorted(job.id for job in jobs if job.template == template_id)
    if made:
        return made[0], "template"
    if any(job.id == template_id for job in jobs):
        return template_id, "id"
    return "", ""


def entry(template: schedules.Schedule, jobs: list) -> Entry:
    words, page_words = word_limits(template.prompt)
    job, job_by = matching_job(template.id, jobs)
    return Entry(id=template.id, name=template.name, purpose=template.purpose, category=template.category, when=template.when,
                 tools=tuple(template.tools), model=template.model, may_file=template.may_file, outputs=outputs_of(template),
                 words=words, page_words=page_words, job=job, job_by=job_by)


def load(root: str | None = None) -> list[Entry]:
    """The catalogue, one entry per template, by id. Raises ScheduleError
    when a template or one of the business's jobs does not load."""
    if root is None:
        from . import config

        root = config.repo_root()
    templates = schedules.load_all(os.path.join(root, TEMPLATES_DIR))
    jobs_dir = os.path.join(root, JOBS_DIR)
    jobs = schedules.load_all(jobs_dir) if os.path.isdir(jobs_dir) else []
    return [entry(template, jobs) for template in templates]
