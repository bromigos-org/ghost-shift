# The installer smoke job

A private agent job tries a Linux installer on the lab's disposable VM and then a smoke check on what it installed, with the lab's infrastructure repository's playbook (lab-infra#1681). The job fails exactly when the playbook fails, and its run says which step it was. Ticket: ticket 4609 (control#5436).

## Running it

Start **Installer smoke** (`.github/workflows/installer-smoke.yml`) from the Actions tab, or let the engine start it, with:

- `installer`: the installer to run, a plain name the playbook knows (letters, digits, `.`, `_`, `+`, `-`; at most 64).
- `smoke_check`: the smoke check to run after it, the same kind of name.
- `limit`: the disposable VM's host in the inventory, or empty for the playbook's own hosts.

The run's page then shows:

- Ansible's own output in the step's log, task by task.
- One line at the top of the run, an error annotation when it failed: `Installer step failed: task "Run the installer" (ansible-playbook exit 2)`, `Smoke check failed: ...`, `Installer step could not reach the VM: ...`, or `Ansible failed before any step ran (...)`.
- The job summary: a table with the installer step and the smoke check, each `passed`, `failed`, `unreachable`, `ignored` (it failed and the playbook let it) or `not run`.
- The step's outputs `outcome` (`passed` or `failed`), `failed_step` (`installer`, `smoke`, `other`, `ansible` or empty) and `exit_code`.

The job is marked failed whenever ansible-playbook exits nonzero, with that same status. Two more cases fail it although Ansible said 0: the installer step or the smoke check never ran (no host matched, every task of it was skipped), and an installer or smoke task that failed and a `rescue` block caught. A failure the playbook marks `ignore_errors` keeps Ansible's pass, and the summary says it was ignored.

## For power users

The job runs one script, which also works by hand from an Ansible controller:

```
python3 scripts/installer_smoke.py run --playbook playbooks/installer-smoke.yml --inventory inventory \
    --installer ubuntu-24.04 --smoke boot [--limit HOST] [--result result.json]
```

- The installer and smoke check reach the playbook as one JSON extra-vars document, `{"installer": ..., "smoke_check": ...}`. `--installer-var` and `--smoke-var` rename the two variables.
- A task belongs to the installer step when its name matches `--installer-task` (a regular expression, case-insensitive; default `install`), to the smoke check when it matches `--smoke-task` (default `smoke`). Name the playbook's tasks to match, or change the patterns.
- It sets `ANSIBLE_STDOUT_CALLBACK=default` and `ANSIBLE_NOCOLOR=1`, since it reads the default callback's lines.
- `--result FILE` writes everything it found as JSON: each task, its step and how it ended.
- `python3 scripts/installer_smoke.py read --rc N LOG` reads a saved ansible-playbook log and the status it ended with, and says the same; it changes nothing.

The workflow's repository variables:

| Variable | Default | What |
| --- | --- | --- |
| `AGENT_LANE` | (the business's) | The private agent lane the job runs on |
| `INSTALLER_SMOKE_PLAYBOOK` | `playbooks/installer-smoke.yml` | The playbook, from the lab's infrastructure repository's `ansible/` folder |
| `INSTALLER_SMOKE_INVENTORY` | `inventory` | The inventory, from the same folder |

The job reads the lab's infrastructure repository with a read-only identity scoped to it, and holds no key of the VM's: the lane reaches the disposable VM by the lab's own scoped access, set up in the lab's infrastructure repository.
