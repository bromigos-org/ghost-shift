"""Question accounting for a single lead job."""

from collections.abc import Iterable


class QuestionBudget:
    """Keep one instance per job and use stable, caller-supplied question IDs."""

    def __init__(self, cap: int = 3):
        if type(cap) is not int or not 1 <= cap <= 3:
            raise ValueError("question cap must be an integer from 1 to 3")
        self._remaining = cap
        self._excluded: set[str] = set()

    def select(self, questions: Iterable[str], *,
               answered: Iterable[str] = ()) -> list[str]:
        """Reserve slots in input order and remember any earlier answers.

        Earlier answers exclude their IDs without consuming new slots.
        Each returned ID consumes a slot for the rest of the job.
        """
        self._excluded.update(answered)
        selected = []
        for question in questions:
            if self._remaining == 0:
                break
            if question in self._excluded:
                continue
            selected.append(question)
            self._excluded.add(question)
            self._remaining -= 1
        return selected
