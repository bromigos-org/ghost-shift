# Third-party notices

This repository is standard-library Python and workflow files. Parts of it are ports of code from other projects. Each is under the MIT licence, except Cloudroom's, which is under the Apache License, Version 2.0; both licence texts are at the end of this file, with each copyright line in its section.

## modelcontextprotocol/python-sdk (installed, not ported)

The `ghosts` and `desk` MCP servers (`scripts/ghosts_mcp.py`, `desk/desk_mcp.py`; docs/media.md, "The ghosts tool's protocol") run on the official MCP Python SDK, `mcp` and `mcp-types` 2.3.0 (https://github.com/modelcontextprotocol/python-sdk, MIT licence), with the packages it depends on. They are installed from PyPI into a venv of their own at run time and on CI, exact versions with every file checked against its SHA-256 (`scripts/mcp-requirements.txt`, `scripts/ensure-mcp.sh`). Nothing of them is in this repository.

## novnc/noVNC (shipped, not ported)

The live view of VECTOR's desk (`deskview/`, docs/desk.md) serves noVNC's browser client: `core/` and `vendor/` of https://github.com/novnc/noVNC release 1.6.0, fetched when the image is built (`deskview/Dockerfile`, checked against its SHA-256) and served unchanged with the release's `LICENSE.txt`. noVNC's core is under the Mozilla Public License 2.0; its vendored pako under the MIT licence (their texts are in that `LICENSE.txt` and the files themselves). Nothing of noVNC is in this repository; `deskview/static/view.js` uses its `RFB` class.

## kasmtech/KasmVNC (shipped, not ported)

The always-on desk's image (`desk/Dockerfile`, docs/desk-always-on.md) installs KasmVNC's server, https://github.com/kasmtech/KasmVNC release 1.5.2, from the release's Debian trixie package (checked against its SHA-256), and runs it unmodified as its own program: its `Xvnc` is the desk's display, and its web client is served from the package. KasmVNC is under the GNU General Public License, version 2; its source is at that release. The image also carries x11vnc (GPL-2.0) from Debian, for the kept noVNC path. Nothing of either is in this repository. If the image is ever distributed outside the lab, their source must be offered with it.

## apache/echarts (shipped, not ported)

Living pages (`deskview/static/pages.js`, docs/pages.md) draw their charts with Apache ECharts 5.6.0: the built `dist/echarts.min.js` of the npm package, fetched when the live view's image is built (`deskview/Dockerfile`) and when the desk is set up (`desk/ensure-desk.sh`), checked against its SHA-256 and served unchanged with the package's `LICENSE` and `NOTICE`. ECharts is under the Apache License, Version 2.0. Nothing of ECharts is in this repository.

## terrastruct/d2 and kevinswiber/mmdflux (shipped, not ported)

Diagrams on pages (`sessions/diagram.py`, docs/pages.md "Diagrams") are laid out by two engines run as programs: d2 0.10.1 (https://github.com/d2lang/d2, Mozilla Public License 2.0), which lays D2 out with its bundled ELK, and mmdflux 2.6.1 (https://github.com/kevinswiber/mmdflux, MIT licence), which reads Mermaid into its layout format. Both release binaries are fetched when the session store's image is built and on CI (`sessions/engines.py`), checked against their SHA-256, and run unchanged; nothing of either is in this repository. Their drawings are never passed on: the store reads only their geometry and paints its own.

## Geist, Geist Mono and Shantell Sans (measurements only)

`sessions/diagram_fonts.json` holds advance widths, per thousand em, measured from Geist and Geist Mono (Vercel, SIL Open Font License 1.1) and Shantell Sans (Arrow Type, SIL Open Font License 1.1), so the diagram painter can size a part for its words without the fonts. No font file is in this repository.

## U.S. Census Bureau name files (data, vendored)

The session store's name screen (`sessions/screen.py`, docs/pages.md "Names are not kept") reads `sessions/screen_names.txt`: every name of the 1990 Census files `dist.male.first` and `dist.female.first`, and the 5,000 most common of `dist.all.last`, lowercased. They are a work of the United States government and in the public domain; the file names its source.

## anthropics/claude-code-action

`scripts/agentlib/sanitizer.py` is derived from the text sanitiser in `src/github/utils/sanitizer.ts`, and its `STEERING_NAMES` list starts from `SENSITIVE_PATHS` in `src/github/operations/restore-config.ts`, both from https://github.com/anthropics/claude-code-action (read at commit 4411a9e9b0283becf4b924f7bce360fd7756c78c).

What was taken: the list of hidden channels (HTML comments, invisible and bidirectional characters, image alt text, link titles, hidden HTML attributes), the credential patterns that are redacted, and the list of steering files.

Deliberate differences from the original:

- Prose is revealed, not rewritten. The original strips HTML comments, alt text, link titles and attribute values, and decodes numeric character entities. Here the text keeps its visible meaning (a task about `placeholder="Search"` stays that task), hidden content is kept and marked as hidden, and entities are left as written. Invisible and bidirectional characters are still removed and credential shapes still redacted.
- A diff is never redacted or normalised. It is shown byte for byte, with invisible characters, carriage returns and whitespace-only changes written out in place; a diff with a credential shape in it is refused before anyone is shown it.
- The steering list is compared without regard to case and has more names (`.cursorrules`, `.cursor/`, `.envrc`, `GEMINI.md`, `.vscode/tasks.json`, `.github/copilot-instructions.md`).

Copyright (c) 2025 Anthropic, PBC. MIT License (text at the end of this file).

## paperclipai/paperclip

`scripts/agentlib/verdict.py` (`coverage_gap`, and the coverage keys of the reviewer's answer) follows `githubCompleteCoverageGap` and the `coverage` part of `githubReviewAssessmentSchema` in https://github.com/paperclipai/paperclip (`server/src/services/chat-github-review-policy.ts`, `packages/shared/src/validators/chat-github.ts`).

What was taken: the reviewer's answer names the files it reviewed and omitted and whether its review is complete, with its limitations; the engine checks that list against its own list of changed files and does not count an assessment that misses one.

Deliberate differences: the comparison is an exact set (a name the change does not touch, or one given twice, voids the approval too, where the original only looks for missing files); the answer is refused in whole when a key is missing, unknown or repeated; an approval that falls short is "reviewer unavailable", not a request to the reviewer to try again in the same session.

Copyright (c) 2025 Paperclip AI. MIT License (text at the end of this file).

## marcus/nightshift

`scripts/agentlib/usage.py` (`reset_from_text`, `_parse_reset`) is ported from `parseClaudeResetTimes` in `internal/tmux/scraper.go` and `parseWeeklyResetTime` in `internal/stats/stats.go` of https://github.com/marcus/nightshift.

What was taken: the text after "Resets" up to the end of the line is the reset; a time zone in parentheses at its end is read and removed; the layouts "Jan 2 at 3:04pm" and "Jan 2 at 3pm"; a date more than a month before now is next year's; a date that has passed moves forward by a week.

Deliberate differences: written for Python's standard library; also reads a time of day alone ("9pm", the next one), a weekday and a time ("Mon 9am"), and the older "limit reached|<unix seconds>" form; an unknown zone is UTC; only a time between now and eight days ahead is returned. The calibrator's idea, that the planner should know each account's measured usage rather than guess, is behind `scripts/agentlib/planner.py` preferring the account with the most room left; no code of it was taken.

Copyright (c) 2026 Marcus Vorwaller. MIT License (text at the end of this file).

## orwa-mahmoud/nightshift

`scripts/agentlib/receipt.py` and the receipt and "decide, record, continue" parts of `prompts/work-new.md` and `prompts/work-fix.md` follow `plugins/nightshift/skills/nightshift/references/templates/receipt-item.md`, `.../templates/parking-lot.md` and `docs/morning-receipt.md` of https://github.com/orwa-mahmoud/nightshift.

What was taken: the receipt's sections and their order (What was delivered, Why, Tried and rejected, Verification, Not verified, Check it yourself, and the parked decisions), "Check it yourself" as one command, one URL or up to three steps with no list of changed files, "Not verified" as each unchecked change with its reason, the rule that the agent's own claim never counts as proof, and the parking-lot rule that an agent with a production-grade default picks it, records it with why and how to roll it back, and continues instead of asking.

Deliberate differences: the receipt is one JSON file the agent writes and the system renders, not Markdown the agent edits; Verification is written by the system from its own jobs' outputs, never by the agent; there is no owner disposition on a decision here (the founders see the list in the status feed); "Found but not fixed" takes the place of the snag log; no Evidence or Outputs section.

Copyright (c) 2026 Orwa Mahmoud. MIT License (text at the end of this file).

## davidondrej/skills (risky-changes)

`prompts/house-rules.md` ("Stand-ins refuse what the real thing refuses; reproduce a bug before fixing it") and checks 8 and 9 of `prompts/review.md` adapt the `risky-changes` skill (`skills/risky-changes/SKILL.md`) of https://github.com/davidondrej/skills (read 2026-11-30).

What was taken: the example "a filter once passed every test but disabled ~99% of the feature on live data", and the point that tests check that code is correct while only measurement against the real thing checks that a change works.

Deliberate differences: the skill asks for research, 10 to 20 live cases, an evals record and the product owner's approval before shipping; here the rule is narrower and checkable in a diff: a test double must refuse what the real service refuses, checked against the repository's real-service test or a recorded real response, a bug fix starts from a failing reproduction, and the reviewer names both as finding classes with the evidence it must cite.

Copyright (c) 2026 David Ondrej. MIT License (text at the end of this file).

## davidondrej/skills (adr-verbatim)

`docs/decisions/README.md` and `prompts/review-decisions.md` adapt the `adr-verbatim` skill (`skills/adr-verbatim/SKILL.md`) of https://github.com/davidondrej/skills (read 2026-11-30), and the decision-record rules its author showed in his talk "What 3,000 hours of AI coding looks like".

What was taken: one decision per file; the title is the decision, not the topic; a status that says who decided and when; timestamp ids instead of numbers, because parallel branches clash on numbers; no guessed reasons, no list of alternatives, no filler; an old record is never rewritten, and a changed decision gets a new record that names the one it supersedes; newer decisions win.

Deliberate differences: the decider is a role, never a person's name; a record's why is only what was said or written; the gate reviewer is shown the records in force and a change it says contradicts one goes to a person, not back to the author; a ghost never records a decision of its own.

Copyright (c) 2026 David Ondrej. MIT License (text at the end of this file).

## davidondrej/skills (handoff)

`scripts/agentlib/handoffnote.py` and `prompts/handoff-note.md` follow the `handoff` skill, `skills/handoff/SKILL.md` of https://github.com/davidondrej/skills.

What was taken: the note's sections and their order (the goal; what is done, partial and not started; the decisions and why; the traps and dead ends; where to look), and its rules: describe state, not instructions ("Auth is implemented; logout is not started", not "Implement logout next"); link existing artifacts by path or URL instead of copying them; keep the why that code alone cannot explain; never a key, token, password or personal data, only where a credential lives; and the next agent treats every claim in it as context to verify against the code, not facts to trust.

Deliberate differences: the note is one JSON object the ghost keeps current as it works, not Markdown written at the end, so a run cut off by its turn limit still leaves one; the system, not the ghost, writes the goal, how the run ended and where its commits are; the ghost's part is held to its shape and dropped whole when anything in it is shaped like a credential; it is kept in the control repository's ledger, bound to the task's fingerprint, and handed to the next run as tagged data; there is no "Why this matters" or "Prompt for the fresh agent" section (the issue and the engine's own prompt are those).

Copyright (c) 2026 David Ondrej. MIT License (text at the end of this file).

## davidondrej/cloudroom

`lead/prompts/purpose.md` is adapted from Cloudroom's thread purpose prompt, `gui/packages/templates/src/templates/generate-thread-purpose.md` of https://github.com/davidondrej/cloudroom (read at commit 890805b5a644260b8c95a21502a77e972a1f1808). The facts-cap the store applies (`sessions/attention.py`: no change pushed, never past 75; not merged, never 100) follows the same template's rule that Git facts limit the percent. The prompt file says it was changed, as section 4(b) of the licence asks.

What was taken: a goal and a state of at most six words and forty characters each, shown as the goal followed by the state; the six stages (10, 25, 50, 75, 90, 100) and that facts, not the reply, cap the stage; the writing rules (past tense once reached, the exact thing the owner must do when it waits on him, no process steps, no ids as subjects, no "I"); keeping the previous goal word for word.

Deliberate differences: a ghost's ticket rather than a chat thread, so the stages are tied to pull requests and merges; the answer is one JSON object checked by code, and the store refuses words with ids, paths or code; the call runs on the lab's local model, once per changed state; the store applies the cap itself whatever the model answers.

Also read, no text taken: Cloudroom's Director plugin (`gui/plugins/director/src/learn.ts`, `prompt.ts`, `pick.ts`), whose learning mode asks before it acts for a fixed number of turns and keeps the user's corrections as their exact words with its own reading of them. Our lead learns the same way (the owner's words kept beside the lead's one-line reading) but graduates a kind of card on measured agreement over its most recent answers, never on a count.

Cloudroom's NOTICE file reads, in part: "Cloudroom GUI is based on BB (https://github.com/get-bb/bb). BB is licensed under the MIT License below. Its copyright and license notice are retained." with "Copyright (c) 2026 Michael Yong" and the MIT licence text (the same as at the end of this file).

Licensed under the Apache License, Version 2.0 (text at the end of this file).

## The MIT License

The text below is the licence of every project above, each under its own copyright line given in its section.

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

## The Apache License, Version 2.0

The licence of davidondrej/cloudroom, above.

```
                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright [yyyy] [name of copyright owner]

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
```
