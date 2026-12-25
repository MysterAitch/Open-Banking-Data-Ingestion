"""A workflow or a script that names a test file names one that exists.

The weekly clock-travel workflow ran `tests/test_clock_travel_probe.py` as its first step.
When the tests moved into layer directories (2026-10-07) that file became
`tests/pages/test_clock_travel_probe.py`, the step failed on a missing file in every leg, and
the suite was not run at another date in the build from then until 2026-12-25.
A missing file fails loudly, but only where somebody reads a scheduled run; here it is refused
where the file is moved.

Scenarios, each decided before the first run:

  1  Every `tests/...py` path named in a workflow or a script under `scripts/` is a file.
  2  At least one such path is named, so the search is known to find what it looks for.
  3  A path that does not exist is reported with the file that names it.
"""

from __future__ import annotations

import re
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
NAMED = re.compile(r"(?<![\w/.*-])tests/[\w/.-]+\.py\b")


def sources() -> list[Path]:
    return sorted(
        [
            *(REPOSITORY / ".github" / "workflows").glob("*.yml"),
            *(REPOSITORY / "scripts").glob("*.sh"),
        ]
    )


def named_in(text: str) -> list[str]:
    return NAMED.findall(text)


def missing(names: dict[str, list[str]], root: Path) -> list[str]:
    return [
        f"{source}: {path}"
        for source, paths in sorted(names.items())
        for path in paths
        if not (root / path).is_file()
    ]


def named() -> dict[str, list[str]]:
    return {
        source.relative_to(REPOSITORY).as_posix(): named_in(source.read_text(encoding="utf-8"))
        for source in sources()
    }


class TestEveryNamedTestFileExists:
    def test_WorkflowsAndScripts_NameOnlyTestFilesThatExist(self):
        assert missing(named(), REPOSITORY) == []

    def test_WorkflowsAndScripts_NameAtLeastOneTestFile(self):
        assert sum(len(paths) for paths in named().values()) >= 1


class TestTheSearchItself:
    def test_NamedIn_FindsAPathAfterACommandAndNotAGlob(self):
        text = "run: python -m pytest -q tests/pages/test_probe.py\n':(glob)tests/**/test_*.py'\n"

        assert named_in(text) == ["tests/pages/test_probe.py"]

    def test_Missing_WhenAFileIsNotThere_NamesItWithWhatNamedIt(self, tmp_path: Path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_here.py").write_text("", encoding="utf-8")
        names = {"a.yml": ["tests/test_here.py", "tests/test_gone.py"]}

        assert missing(names, tmp_path) == ["a.yml: tests/test_gone.py"]
