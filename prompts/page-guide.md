# The page guide: what each widget is for

For anyone who makes or changes a company page (a Dossier): a ghost with `page_make` or `page_edit`, VECTOR on its desk, a scheduled job's page file. A page is read by a founder at a glance, often on a phone or on a call's shared screen. It should show what changed and what needs someone, with numbers as numbers, on one screen.

The reference for every widget's fields is [docs/pages.md](../docs/pages.md#widgets). This guide says which widget to pick and the four rules a ghost's page is checked against before it is saved (`scripts/agentlib/pagefile.py` `lint`). A `page_make` or `page_edit` that breaks a rule is refused: nothing is sent, and the refusal names each rule, where on the page it broke, and this guide. Change the page and save it again.

## Pick the widget by what it shows

| If the page needs to show | Use | Not |
| --- | --- | --- |
| One figure and how it moved (merged this week, waiting on you, cost so far) | `number` | a note line "Merged: 12" |
| How a figure moved over days or weeks | `series` | a list of dates and numbers |
| A breakdown: how many per project, per state, per model | `bars` | a note with one line per group |
| Progress toward a goal with a target and milestones | `progress` | a number with "of 100" in its title |
| How close a goal is to its target | `progress` with `options.look: gauge`; use `store.goals` for tickets done out of those labelled with the objective | treating tickets closed as proof the goal's check passed |
| Rows with several facts each, to compare across columns | `table` (from a source, or written in `options.columns` and `rows`) | a fenced block of aligned text |
| Pieces of work, sessions or items people open | `list` (each row linked) | a note with links |
| How each row moved lately | `list` with a sparkline (`map.spark: by_day`, `map.spark_value: used` on `store.plans`) | a series per row |
| Work moving through stages | `board` (columns of cards) | a list with the stage in each line |
| How many went from one stage to the next | `flow` over `store.flow` for bands sized by count | a sentence per stage |
| When things happen (runs by hour and day) | `heatmap` over `store.activity` | a table of 168 cells |
| What happened, in order, each linking to what it was | `timeline` over `store.shipped` moments | a dated bullet list |
| Steps or to-dos that get ticked off | `checklist` | a note of "- [x]" lines |
| Decisions, with who made each and why | `decisions` | a note of "We decided..." paragraphs |
| How something works: parts and what flows between them | `diagram` (D2 or Mermaid, a hover line per part) | a box drawing in a note |
| Which paths work actually took, with counts on the arrows | `diagram` with `source.name: store.flow` instead of written source | maintaining the graph by hand |
| What a run made: renders, charts, screenshots | `picture` | a link to a file |
| A ticket's latest design render or theme preview | `picture` with `options.ticket` (also accepted as `render`); use `options.name` to match a filename like `theme` | copying a new file key after every run |
| Clips to compare by eye | `video` | links to clips |
| A company's emails with their numbers | `email` | a table of subject lines |
| Another page of the same company inside this one | `embed` | a copy of its widgets |
| Something people explore: a calculator, a filterable table | `html` | a static table when nobody needs to filter it |
| What the figures mean, what changed and why, what to do next | `note` | the figures themselves |

A note is for meaning, not for figures. "Three pull requests stalled on the same review rule; the fix is in review" is a note. "Merged: 12 / Open: 4 / Stuck: 3" is three `number` widgets. In a written document (`layout: "document"`), a note can carry a live figure in its words as `{{id}}`, the id of a `number` widget on the same page; never type the number in by hand.

## Lead with what changed

Put first what changed since the page was last read, or what needs someone: the stuck work, the figure that moved, the decision waiting. Steady background figures come after. The first row of the grid is what a founder sees without scrolling, so spend it on what they would act on.

Pictures go on a page only when they show something words or numbers cannot: a render to judge, a chart the run drew, a before and after. A decorative picture pushes what matters off the screen.

## The four rules a ghost's page is checked against

### one-screen

On a grid page (`layout` `grid`, or none), the widgets fit one screen: six rows of the twelve-column grid, 72 cells. Each size class takes its columns times its rows (`deskview/static/pages.css`):

| Size | Columns by rows | Cells |
| --- | --- | --- |
| `compact` | 3 by 1 | 3 |
| `standard` (the default) | 4 by 1 | 4 |
| `wide` | 8 by 1 | 8 |
| `tall` | 4 by 2 | 8 |
| `large` | 8 by 2 | 16 |

Over 72 cells is refused. Make figures `compact`, keep `large` for the one chart that matters, or move the detail to a page of its own and `embed` or link it. A `column`, `document` or `deck` page scrolls by design and is not held to this.

### numbers-as-widgets

A note whose lines are mostly a label and a number ("Merged: 12", "- **Pass rate:** 87%", a table row "| Open | 4 |") is refused when at least three of its lines are such figures and they are more than half of its lines (headings, blank lines and fences not counted). Show each figure as a `number`, `series` or `bars` widget that reads its source, so it stays current and says how old it is, and keep the note for what the figures mean.

### empty-state

Every widget that reads a source says in its hint why it might show nothing, as a sentence starting "Empty when" and going on to say when: "Pull requests merged in the last 7 days. Empty when nothing merged this week." "Empty when." on its own says nothing and is refused like no hint at all. A blank widget with no reason reads as broken; with the reason it reads as good news or as "not counted yet". The store keeps a hint to 160 characters, so keep the first sentence short.

### names-not-ids

Every word a person reads (the page's title and about line, each widget's title and hint, a note's text, a checklist's or a board's lines, a written table's cells, a timeline's moments, a diagram's caption and hovers) names things as people do: a ghost by its callsign, work by its title, a page by its title. No session or page id, no session number, no UUID, no commit hash, no long run of digits. A ticket's own key beside its title stays ("Write the page guide"). An embedded page's id, a source's path, a link's address and a stored file's key are not words a person reads, and are not checked.

## After a refusal

The refusal says each broken rule, why, and where (`widget stuck`, `widget plan: 4 of 5 lines are a label and a number`, `area 84`). Fix each one, then save again with `page_make` (the same `name`) or `page_edit` (the same `base`). If a page you are editing broke a rule before you opened it, fix that rule too: change only what the rule needs, and leave the rest of the layout as it was.
