import copy
import json
import os
from pathlib import Path
import re
import sys

import test_broker as fixture

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import account_source  # noqa: E402


def setUpModule() -> None:
    fixture.setUpModule()


def environment(text: str, job: str, account: str) -> str:
    block = re.search(rf"(?ms)^  {job}:\n(.*?)(?=^  [a-z_]+:|\Z)", text).group(1)
    value = re.search(r"(?m)^    environment: (.+)$", block).group(1)

    def expand(match: re.Match[str]) -> str:
        # These checked-in expressions use string equality and &&/|| only;
        # inputs.account is a workflow_dispatch string, including '0'.
        expression = match.group(1).replace("inputs.account", repr(account))
        expression = expression.replace("&&", " and ").replace("||", " or ")
        return str(eval(expression, {"__builtins__": {}}, {}))  # noqa: S307 - own workflow expressions

    return re.sub(r"\$\{\{(.*?)\}\}", expand, value)


class ReviewGateIdentity(fixture.Case):
    def setUp(self) -> None:
        super().setUp()
        raw = copy.deepcopy(fixture.CONFIG)
        for name in ("review.yml", "work.yml"):
            raw["businesses"]["example"]["workflows"][f".github/workflows/{name}"].append("review-gate")
        self.settings = fixture.broker.parse_config(json.dumps(raw))
        self.broker = fixture.broker.Broker(settings=self.settings, accounts_dir=self.dir.name,
                                           jwks=self.broker.jwks, clock=lambda: self.now,
                                           log=lambda **fields: self.lines.append(fields))
        # No subscription exists: a gate ticket must still redeem only the
        # business review key, never a substituted Claude account's token.
        for number in (1, 2):
            os.unlink(os.path.join(self.dir.name, "example", f"claude_{number}"))
        self.review_key = "sk-review-" + "r" * 32
        Path(self.dir.name, "example", "review_key").write_text(self.review_key + "\n", encoding="ascii")

    def test_zero_claude_account_redeems_review_key_and_positive_identity_is_preserved(self) -> None:
        run = 700000
        for name in ("review.yml", "work.yml"):
            checked_in = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
            regenerated = account_source.to_broker(account_source.to_github_secrets(checked_in, name), name)
            for source, text in (("checked-in", checked_in), ("regenerated", regenerated)):
                for account, expected in (("0", 1), ("2", 2)):
                    with self.subTest(workflow=name, source=source, account=account):
                        run += 1
                        workflow = f"{fixture.REPO}/.github/workflows/{name}@refs/heads/main"
                        ticket = self.ticket("review-gate", environment=environment(text, "gateticket", account),
                                             workflow_ref=workflow, job_workflow_ref=workflow, run_id=str(run))
                        self.assertEqual(self.last()["account"], expected)
                        self.assertEqual(self.redeem(ticket), (200, {"gateway_key": self.review_key}))

    def test_fallback_identity_retains_tenant_environment_and_purpose_refusals(self) -> None:
        text = (ROOT / ".github" / "workflows" / "review.yml").read_text(encoding="utf-8")
        base = {"environment": environment(text, "gateticket", "0"),
                "workflow_ref": fixture.REVIEW, "job_workflow_ref": fixture.REVIEW}
        cases = (
            ({"repository_owner_id": "1000009"}, "review-gate", "wrong_owner"),
            ({"repository_id": "2000003"}, "review-gate", "unknown_repository"),
            ({"environment": "agent-account-0"}, "review-gate", "bad_environment"),
            ({"environment": environment(text, "gateticket", "01")}, "review-gate", "bad_environment"),
            ({"environment": environment(text, "gateticket", "100")}, "review-gate", "bad_environment"),
            ({}, "author", "wrong_purpose"),
            ({"environment": environment(text, "ticket", "0")}, "review", "bad_environment"),
        )
        for changes, purpose, reason in cases:
            with self.subTest(changes=changes, purpose=purpose):
                self.refused(fixture.sign(fixture.claims(**{**base, **changes})), reason, purpose=purpose)
