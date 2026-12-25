"""The release script's wait for a build survives a poll that could not be answered.

The wait asks GitHub every twenty seconds what this commit's build has done. On 2026-12-25 one
of those questions met a network error eight polls in, and the script ended there: the tag was
already pushed, the build went on to succeed, and the release was left to be finished by hand.
A poll that cannot be answered says nothing about the build, so the wait goes on; a build that
has concluded badly is an answer, and stops at once.

The function is run as the script has it, with `gh` replaced by a stand-in that reads its
answers from a file. Scenarios, each decided before the first run:

  1  Two polls fail, the third says the build succeeded: exit 0, and each failed poll is said.
  2  Every poll fails: the wait ends at its limit, exit 1, saying the build did not complete.
  3  The build concluded in failure: exit 1 on that poll, with no further polls.
  4  The build is still running: said once per poll, then success.

Not held here: that only this commit's run is read. The stand-in answers after that
selection, which is made inside `gh`.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY / "scripts" / "release.sh"
SHA = "a" * 40


def bash() -> str:
    """Git's bash. On Windows the first `bash` on the path can be the one that starts WSL."""
    found: str | None
    if sys.platform != "win32":
        found = shutil.which("bash")
    else:
        # git.exe is at cmd/ or mingw64/bin/ under Git's folder, depending on who asks.
        git = shutil.which("git")
        folders = Path(git).resolve().parents[:3] if git else ()
        beside = [folder / "bin" / "bash.exe" for folder in folders]
        found = next((str(path) for path in beside if path.is_file()), None)
    if found is None:
        pytest.skip("no bash to run the release script's function with")
    return found


def function(name: str) -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    found = re.search(rf"^{name}\(\) +\{{[^\n]*\}}$", text, re.MULTILINE) or re.search(
        rf"^{name}\(\) +\{{.*?^\}}$", text, re.MULTILINE | re.DOTALL
    )
    assert found is not None, f"{name} is not a function in the release script"
    return found.group(0)


# Each line of `answers` is one poll: FAIL, or what `gh run list --jq` would print.
# A function and not a file on the path: a Windows folder in bash's path is split at its colon,
# and the real `gh` answered in its place.
STAND_IN = """gh() {
  local count answer
  count=$(cat "$POLLS" 2>/dev/null || echo 0)
  count=$((count + 1))
  echo "$count" > "$POLLS"
  answer=$(sed -n "${count}p" "$ANSWERS")
  [ -n "$answer" ] || answer=$(tail -n 1 "$ANSWERS")
  if [ "$answer" = "FAIL" ]; then
    echo 'failed to get runs: net/http: TLS handshake timeout' >&2
    return 1
  fi
  printf '%s\\n' "$answer"
}"""


def wait(tmp_path: Path, answers: list[str], limit: int = 5) -> tuple[int, str, int]:
    """Run `await_run` against the answers; return its exit code, output, and polls made."""
    (tmp_path / "answers").write_text("\n".join(answers) + "\n", encoding="utf-8", newline="\n")
    harness = "\n".join(
        [
            "set -euo pipefail",
            f'ANSWERS="{(tmp_path / "answers").as_posix()}"',
            f'POLLS="{(tmp_path / "polls").as_posix()}"',
            STAND_IN,
            f"SHA={SHA}",
            "POLL_SECONDS=0",
            f"POLL_LIMIT={limit}",
            function("say"),
            function("fail"),
            function("await_run"),
            "await_run v0.0.0",
        ]
    )
    (tmp_path / "harness.sh").write_text(harness, encoding="utf-8", newline="\n")
    ran = subprocess.run(  # noqa: S603 - the repository's own script, fixed argv
        [bash(), (tmp_path / "harness.sh").as_posix()],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    polls = int((tmp_path / "polls").read_text().strip()) if (tmp_path / "polls").exists() else 0
    return ran.returncode, ran.stdout + ran.stderr, polls


class TestTheWaitForABuild:
    def test_Wait_WhenTwoPollsFailThenTheBuildSucceeds_GoesOnAndSucceeds(self, tmp_path):
        code, said, polls = wait(tmp_path, ["FAIL", "FAIL", "completed success"])

        assert code == 0, said
        assert polls == 3
        assert said.count("could not be asked") == 2
        assert "v0.0.0 build: success" in said

    def test_Wait_WhenEveryPollFails_EndsAtItsLimitSayingTheBuildDidNotComplete(self, tmp_path):
        code, said, polls = wait(tmp_path, ["FAIL"], limit=4)

        assert code == 1
        assert polls == 4
        assert "did not complete" in said

    def test_Wait_WhenTheBuildConcludedInFailure_StopsOnThatPoll(self, tmp_path):
        code, said, polls = wait(tmp_path, ["in_progress -", "completed failure", "FAIL"])

        assert code == 1
        assert polls == 2
        assert "concluded: failure" in said

    def test_Wait_WhenTheBuildIsStillRunning_SaysSoOncePerPoll(self, tmp_path):
        code, said, polls = wait(tmp_path, ["queued -", "in_progress -", "completed success"])

        assert code == 0, said
        assert polls == 3
        assert said.count("waiting on v0.0.0 build") == 2
