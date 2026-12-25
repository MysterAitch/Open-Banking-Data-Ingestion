"""A release is refused while a scheduled workflow's latest run is red.

The weekly clock-travel workflow failed every week from 2026-08-17 to 2026-12-21, eighteen
runs, and nobody saw one of them: a scheduled run reports to nobody who is watching.
A release is the one moment somebody always is, so the release script asks first.

Scenarios, each decided before the first run:

  1  A workflow is scheduled when its file has a `schedule:` trigger. In this repository that
     is `clock-travel.yml`, and not `publish.yml` or `browser-tests.yml`.
  2  Latest completed run succeeded: exit 0, one quiet line.
  3  Latest completed run failed: exit 1, naming the workflow, the day, the run's address, and
     the variable that lets a release through.
  4  That variable set: exit 0, and the failure is still said.
  5  No run has ever completed: exit 0, said, because a new workflow has no answer yet.
  6  The question could not be asked: exit 2, which is neither answer.
  7  Several workflows, one red: exit 1, and only the red one is named as failing.
  8  The release script asks before it pushes anything.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

REPOSITORY = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY / "scripts" / "scheduled_runs.py"

GREEN = {
    "conclusion": "success",
    "createdAt": "2026-12-21T06:17:00Z",
    "url": "https://example.invalid/runs/1",
}
RED = {
    "conclusion": "failure",
    "createdAt": "2026-12-21T06:17:00Z",
    "url": "https://example.invalid/runs/2",
}


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("scheduled_runs_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def workflows(tmp_path: Path, **files: str) -> Path:
    for name, text in files.items():
        (tmp_path / f"{name}.yml").write_text(text, encoding="utf-8")
    return tmp_path


WEEKLY = 'name: weekly\non:\n  schedule:\n    - cron: "17 6 * * 1"\n  workflow_dispatch:\n'
NIGHTLY = 'name: nightly\non:\n  schedule:\n    - cron: "5 2 * * *"\n'
ON_PUSH = "name: push\non:\n  push:\n    branches: [main]\n"
# The word in a comment and in a step's name, which is not a trigger.
MENTIONS = (
    "name: talk\n# no schedule: run by hand\non:\n  workflow_dispatch:\n"
    "jobs:\n  a:\n    name: schedule\n"
)


class TestWhichWorkflowsAreScheduled:
    def test_Scheduled_InThisRepository_IsTheClockTravelWorkflowAlone(self, gate):
        found = gate.scheduled(REPOSITORY / ".github" / "workflows")

        assert "clock-travel.yml" in found
        assert "publish.yml" not in found
        assert "browser-tests.yml" not in found

    def test_Scheduled_WhenTheWordIsOnlyACommentOrAName_IsNotCounted(self, gate, tmp_path):
        directory = workflows(tmp_path, weekly=WEEKLY, push=ON_PUSH, talk=MENTIONS)

        assert gate.scheduled(directory) == ["weekly.yml"]


class TestTheVerdict:
    def run(self, gate, tmp_path, answers, capsys, override=False):
        directory = workflows(tmp_path, weekly=WEEKLY, nightly=NIGHTLY, push=ON_PUSH)

        def ask(workflow: str):
            answer = answers[workflow]
            if isinstance(answer, Exception):
                raise answer
            return answer

        code = gate.judge(directory, ask, let_through=override)
        return code, capsys.readouterr()

    def test_Judge_WhenEveryLatestRunSucceeded_PassesQuietly(self, gate, tmp_path, capsys):
        code, said = self.run(gate, tmp_path, {"weekly.yml": GREEN, "nightly.yml": GREEN}, capsys)

        assert code == 0
        assert said.err == ""
        assert said.out.count("\n") == 1

    def test_Judge_WhenALatestRunFailed_RefusesAndSaysWhichWhenWhereAndTheWayThrough(
        self, gate, tmp_path, capsys
    ):
        code, said = self.run(gate, tmp_path, {"weekly.yml": RED, "nightly.yml": GREEN}, capsys)

        assert code == 1
        assert "weekly.yml" in said.err
        assert "nightly.yml" not in said.err
        assert "2026-12-21" in said.err
        assert RED["url"] in said.err
        assert gate.LET_THROUGH in said.err

    def test_Judge_WhenFailedAndLetThrough_PassesAndStillSaysTheFailure(
        self, gate, tmp_path, capsys
    ):
        code, said = self.run(
            gate, tmp_path, {"weekly.yml": RED, "nightly.yml": GREEN}, capsys, override=True
        )

        assert code == 0
        assert "weekly.yml" in said.err
        assert RED["url"] in said.err

    def test_Judge_WhenNoRunHasEverCompleted_PassesAndSaysSo(self, gate, tmp_path, capsys):
        code, said = self.run(gate, tmp_path, {"weekly.yml": None, "nightly.yml": GREEN}, capsys)

        assert code == 0
        assert "weekly.yml" in said.out
        assert "never" in said.out

    def test_Judge_WhenTheQuestionCannotBeAsked_IsNeitherAnswer(self, gate, tmp_path, capsys):
        code, said = self.run(
            gate, tmp_path, {"weekly.yml": OSError("no gh"), "nightly.yml": GREEN}, capsys
        )

        assert code == 2
        assert "weekly.yml" in said.err
        assert "could not be asked" in said.err

    def test_Judge_WhenTheQuestionCannotBeAsked_IsNotLetThrough(self, gate, tmp_path, capsys):
        code, _ = self.run(
            gate,
            tmp_path,
            {"weekly.yml": OSError("no gh"), "nightly.yml": GREEN},
            capsys,
            override=True,
        )

        assert code == 2

    @pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "startup_failure"])
    def test_Judge_WhenTheLatestRunEndedAnyWayButSuccess_Refuses(
        self, gate, tmp_path, capsys, conclusion
    ):
        ended = {**RED, "conclusion": conclusion}

        code, said = self.run(gate, tmp_path, {"weekly.yml": ended, "nightly.yml": GREEN}, capsys)

        assert code == 1
        assert conclusion in said.err


class TestTheReleaseAsksFirst:
    def test_ReleaseScript_AsksAboutScheduledRuns_BeforeItPushes(self):
        text = (REPOSITORY / "scripts" / "release.sh").read_text(encoding="utf-8")

        assert "scripts/scheduled_runs.py" in text
        assert text.index("scripts/scheduled_runs.py") < text.index("git push origin main")
