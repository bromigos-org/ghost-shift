import copy

from .github import GitHubError


class Reads:
    def __init__(self, gh, cfg):
        self._gh = gh
        self._control = (cfg.org, cfg.control_repo)
        self._label = cfg.label("state")
        self._answers = {}
        self._ledgers = set()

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
