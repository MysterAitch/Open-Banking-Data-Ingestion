"""A requirement's evidence is a file that exists.

The requirements name the test or module that shows each claim.
When `src` and `tests` were split into layer packages, 138 of the 176 paths they cited stopped
existing and nothing noticed, so every "DONE" pointed at nothing for two months.
A moved or renamed file now fails here, in the change that moves it.

Scenarios, each decided before the first run:

  1  Every backticked repository path in `docs/requirements/` names a file, or a pattern that
     matches at least one.
  2  The reader used for that finds a path that does not exist, a pattern that matches nothing,
     and leaves alone a backticked word that is not a path.
  3  Every backticked test function or test class the requirements name is defined somewhere
     under `tests/`; a name nothing defines is reported, and a file name is not read as one.

What neither holds: that the cited test asserts the requirement's own sentence.
"""

from __future__ import annotations

import re
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
REQUIREMENTS = REPOSITORY / "docs" / "requirements"
CITED = re.compile(r"`((?:tests|src|docs|scripts|applier)/[^`\s]+)`")


def missing_from(text: str, root: Path) -> list[str]:
    """The cited paths in `text` that name nothing under `root`."""
    return sorted(
        path
        for path in set(CITED.findall(text))
        if not (any(root.glob(path)) if "*" in path else (root / path).exists())
    )


NAMED_TEST = re.compile(r"`(test_\w+|Test[A-Z]\w+)`")
DEFINED = re.compile(r"^\s*(?:def|class) (test_\w+|Test\w+)", re.MULTILINE)


def defined_tests(tests: Path) -> set[str]:
    """Every test function and test class defined under `tests`."""
    return {
        name
        for source in tests.rglob("*.py")
        for name in DEFINED.findall(source.read_text(encoding="utf-8"))
    }


def undefined_in(text: str, defined: set[str]) -> list[str]:
    """The test names `text` cites in backticks that nothing defines."""
    return sorted(set(NAMED_TEST.findall(text)) - defined)


class TestEveryCitedPathExists:
    def test_Requirements_AsCommitted_CiteNoFileThatDoesNotExist(self):
        documents = sorted(REQUIREMENTS.glob("*.md"))
        missing = {
            document.name: found
            for document in documents
            if (found := missing_from(document.read_text(encoding="utf-8"), REPOSITORY))
        }

        assert len(documents) >= 6, "the requirements are not where this test reads them"
        assert missing == {}

    def test_Requirements_AsCommitted_CiteEnoughPathsForTheCheckToMeanSomething(self):
        cited = {
            path
            for document in REQUIREMENTS.glob("*.md")
            for path in CITED.findall(document.read_text(encoding="utf-8"))
        }

        assert len(cited) > 100


class TestEveryCitedTestExists:
    """A row that names its test is held to the name: a test renamed or deleted fails here.

    The name is looked for anywhere under `tests/`, not only in the file cited beside it, since
    a row often names several files and then several tests.
    """

    def test_Requirements_AsCommitted_NameNoTestThatIsNotDefined(self):
        defined = defined_tests(REPOSITORY / "tests")
        missing = {
            document.name: found
            for document in sorted(REQUIREMENTS.glob("*.md"))
            if (found := undefined_in(document.read_text(encoding="utf-8"), defined))
        }

        assert missing == {}

    def test_Requirements_AsCommitted_NameEnoughTestsForTheCheckToMeanSomething(self):
        named = {
            name
            for document in REQUIREMENTS.glob("*.md")
            for name in NAMED_TEST.findall(document.read_text(encoding="utf-8"))
        }

        # Measured six on 2026-12-25: most rows cite a file and no test by name.
        assert len(named) >= 5

    def test_Name_ThatNoFileDefines_IsReported_AndADefinedFunctionOrClassIsNot(self, tmp_path):
        (tmp_path / "read").mkdir()
        (tmp_path / "read" / "test_kept.py").write_text(
            "class TestKept:\n    def test_Page_WhenServed_Answers(self):\n        pass\n",
            encoding="utf-8",
        )
        text = "`test_Page_WhenServed_Answers`, `TestKept`, `test_Page_Renamed`, `TestGone`"

        assert undefined_in(text, defined_tests(tmp_path)) == ["TestGone", "test_Page_Renamed"]

    def test_BacktickedFileName_IsNotReadAsATestName(self, tmp_path):
        assert undefined_in("`tests/read/test_kept.py` and `test_kept.py`", set()) == []


class TestTheReaderFindsAMissingFile:
    def test_Path_ThatNamesNoFile_IsReported(self, tmp_path):
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_kept.py").write_text("", encoding="utf-8")

        text = "DONE - `tests/test_kept.py` and `tests/test_moved.py`"

        assert missing_from(text, tmp_path) == ["tests/test_moved.py"]

    def test_Pattern_ThatMatchesNothing_IsReported_AndOneThatMatchesIsNot(self, tmp_path):
        (tmp_path / "tests" / "read").mkdir(parents=True)
        (tmp_path / "tests" / "read" / "test_rule_one.py").write_text("", encoding="utf-8")

        text = "`tests/*/test_rule*.py`, `tests/test_rule*.py`"

        assert missing_from(text, tmp_path) == ["tests/test_rule*.py"]

    def test_BacktickedWord_ThatIsNotAPath_IsNotRead(self, tmp_path):
        assert missing_from("`statement_span` holds the rule; `Store.land` writes", tmp_path) == []
