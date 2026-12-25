"""The release script's "tests changed since the last tag" gate can see the tests.

The gate lists changed test files by a git pathspec.
When the tests moved into layer directories the pathspec still named the old flat place, matched
nothing, and the gate ran no test while reporting that no test file had changed.

Scenarios, each decided before the first run:

  1  The pathspec the script uses matches exactly the test files git tracks: every `test_*.py`
     under `tests/`, at any depth.
  2  The script uses one pathspec for that list, so there is one thing to hold.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY / "scripts" / "release.sh"
CHANGED_TESTS = re.compile(r"git diff --name-only [^\n]*-- '([^']+)'\)")


def pathspecs() -> list[str]:
    return CHANGED_TESTS.findall(SCRIPT.read_text(encoding="utf-8"))


def tracked(pathspec: str) -> set[str]:
    listed = subprocess.run(  # noqa: S603
        ["git", "ls-files", "--", pathspec],  # noqa: S607
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=True,
    )
    return set(listed.stdout.split())


class TestTheGateSeesTheTests:
    def test_Script_ListsChangedTestsByOnePathspec(self):
        assert len(pathspecs()) == 1

    def test_Pathspec_MatchesExactlyTheTrackedTestFiles_AtAnyDepth(self):
        (pathspec,) = pathspecs()
        every = {
            name for name in tracked("tests") if re.fullmatch(r"tests/(.+/)?test_[^/]+\.py", name)
        }

        assert len(every) > 300, "git lists too few test files for the comparison to mean anything"
        assert tracked(pathspec) == every
