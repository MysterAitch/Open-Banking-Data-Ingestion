"""Say whether each scheduled workflow's latest completed run succeeded.

A scheduled run reports to nobody who is watching. The weekly clock-travel workflow failed
eighteen weeks running (2026-08-17 to 2026-12-21) before anybody looked, and for ten of them
it had stopped at its first step. The release script runs this before it pushes, because a
release is the one moment somebody is always reading the output.

It asks one question per workflow, and the answer has three values, kept apart by exit code:

  0  every latest completed run succeeded (or a workflow has never completed a run)
  1  one did not: named, with its day and address
  2  the question could not be asked, which is not an answer either way

The latest COMPLETED run of any kind counts, not only a scheduled one, so repairing a red
workflow and running it by hand clears the refusal without waiting a week.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPOSITORY = Path(__file__).resolve().parent.parent
WORKFLOWS = REPOSITORY / ".github" / "workflows"

#: Set to 1 to release while a scheduled workflow is red. The failure is still printed.
LET_THROUGH = "OBDI_RELEASE_DESPITE_SCHEDULED"

#: A `schedule:` key on a line of its own, indented under `on:`. A comment or a step's name
#: that uses the word has other text on the line.
TRIGGER = re.compile(r"^[ \t]+schedule:[ \t]*$", re.MULTILINE)

Run = dict[str, Any]


def scheduled(directory: Path) -> list[str]:
    """The workflow files in `directory` that run on a schedule, by name."""
    return sorted(
        path.name
        for path in directory.glob("*.yml")
        if TRIGGER.search(path.read_text(encoding="utf-8"))
    )


def latest_completed(workflow: str) -> Run | None:
    """The newest completed run of `workflow` on main, or None when there has been none."""
    asked = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [  # noqa: S607
            "gh", "run", "list", "--workflow", workflow, "--branch", "main",
            "--status", "completed", "--limit", "1", "--json", "conclusion,createdAt,url",
        ],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )  # fmt: skip
    runs = json.loads(asked.stdout)
    return runs[0] if runs else None


def judge(directory: Path, ask: Callable[[str], Run | None], *, let_through: bool) -> int:
    """Print what each scheduled workflow last did, and return the exit code."""
    red: list[str] = []
    unknown: list[str] = []
    fine = 0
    for workflow in scheduled(directory):
        try:
            run = ask(workflow)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            unknown.append(f"{workflow}: could not be asked ({type(exc).__name__}: {exc})")
            continue
        if run is None:
            print(f"scheduled: {workflow} has never completed a run")
        elif run["conclusion"] == "success":
            fine += 1
        else:
            red.append(
                f"{workflow}: latest run {run['conclusion']} on {run['createdAt'][:10]} "
                f"- {run['url']}"
            )
    if unknown:
        print("SCHEDULED RUNS NOT KNOWN:", file=sys.stderr)
        for line in unknown:
            print(f"  {line}", file=sys.stderr)
        return 2
    if red:
        print("A SCHEDULED WORKFLOW IS RED:", file=sys.stderr)
        for line in red:
            print(f"  {line}", file=sys.stderr)
        if let_through:
            print(f"  released anyway: {LET_THROUGH} is set", file=sys.stderr)
            return 0
        print(
            f"  repair it and run it by hand, or set {LET_THROUGH}=1 to release anyway",
            file=sys.stderr,
        )
        return 1
    if fine:
        print(f"scheduled: {fine} workflow(s), latest run of each succeeded")
    return 0


def main() -> int:
    return judge(WORKFLOWS, latest_completed, let_through=os.environ.get(LET_THROUGH) == "1")


if __name__ == "__main__":
    raise SystemExit(main())
