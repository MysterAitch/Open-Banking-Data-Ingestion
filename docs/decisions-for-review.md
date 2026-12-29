# Decisions taken without asking, for the owner to review

Work done while the owner is away sometimes needs a choice that is theirs to make. Where it can be
undone, it is made and written here, newest first, instead of waiting. Each entry says what was
chosen, what was passed over, and how to change it. An entry leaves when the owner has ruled on
it; the ruling then lives where the thing itself is described.

| Date | Chosen | Passed over, and why | To change it |
|------|--------|----------------------|--------------|
| 2026-12-28 | An account fed by statements alone is asked for its next one after the same 45 days as every other account | Asking as soon as a closing day passes: a bank can take days to issue one, and Today would ask before it exists | `STALE_AGREEMENT_DAYS` in `src/obdi/read/overview.py`, which moves every account together |
| 2026-12-28 | An account with fewer than three statements, or a quarterly one, is never said to be due | Guessing a rhythm from two closings, which could be a coincidence | `cadence_of` in `src/obdi/verify/statement_span.py` |
| 2026-12-28 | 0.4.413 keeps its tag though it has no image, and 0.4.414 carries its changes | Moving the tag: a published tag that changes meaning is worse than a gap | Nothing to change; recorded so the gap is not a puzzle |
