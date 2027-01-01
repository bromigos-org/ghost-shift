import copy

from .github import GitHubError


class Reads:
    def __init__(self, gh, cfg):
        self._gh, self._cfg = gh, cfg
        self._control = (cfg.org, cfg.control_repo)
        self._label = cfg.label("state")
        self._answers = {}
        self._ledgers = set()
        # ledgerread.matching's whole reads of a ledger, once for this Plan (it hands out copies of the lines asked for).
        self.matching_memo = {}
        # The session store's copy of each ledger, as Plan was given it: {ledger: its part}, or None. A ledger the store
        # has lines of that GitHub has not is read from it (ledgerread.matching), or the scope can't be told.
        self.store_parts = None

    def again(self) -> "Reads":
        """One that has read nothing yet, with the same copy: for a decision that looks at GitHub as it is now."""
        fresh = Reads(self._gh, self._cfg)
        fresh.store_parts = self.store_parts
        return fresh

    def __getattr__(self, name):
        method = getattr(self._gh, name)
        if name not in ("issues", "labelled_issues_graphql", "comments", "workflow_run", "repo"):
            return method

        def read(*args, **kwargs):
            cached = args[:2] == self._control
            if name == "issues":
                cached = cached and kwargs.get("labels") == self._label and kwargs.get("state") == "all"
            elif name == "labelled_issues_graphql":
                cached = cached and len(args) == 3 and args[2] == self._label
            elif name == "comments":
                cached = cached and len(args) == 3 and args[2] in self._ledgers
            if not cached:
                return method(*args, **kwargs)
            key = (name, args, tuple(sorted(kwargs.items())))
            if key not in self._answers:
                try:
                    answer = method(*args, **kwargs)
                except GitHubError as error:
                    answer = error
                self._answers[key] = copy.deepcopy(answer) if not isinstance(answer, GitHubError) else answer
                if name in ("issues", "labelled_issues_graphql") and isinstance(answer, list):
                    self._ledgers.update(row["number"] for row in answer if isinstance(row, dict) and isinstance(row.get("number"), int))
            answer = self._answers[key]
            if isinstance(answer, GitHubError):
                raise answer
            return copy.deepcopy(answer)

        return read
