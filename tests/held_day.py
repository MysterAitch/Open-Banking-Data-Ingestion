"""Hold the clock to the day a test file's answers were worked out against.

A file that fixes `TODAY` when it is loaded and then serves pages that read the clock at each
request has two clocks, and they disagree whenever midnight UTC falls between the load and the
request.
The 0.4.394 build ran from 23:56 to 00:08 and failed five tests in three such files, on a commit
that had passed an hour earlier and passed again on the re-run.

`held_to` puts the clock at midday on the given day, still ticking, so every request in the file
reads the day its expected answers were written for.
Use it from an autouse fixture scoped at least as widely as whatever builds the world or starts
the server, and have the first fixture of that chain take it as an argument.
Autouse alone does not order it first: a module-scoped server that another autouse fixture asks
for was built before the clock was held, and its world was a day ahead of the file's answers.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, time

import time_machine


@contextmanager
def held_to(day: date) -> Iterator[None]:
    with time_machine.travel(datetime.combine(day, time(12), tzinfo=UTC), tick=True):
        yield
