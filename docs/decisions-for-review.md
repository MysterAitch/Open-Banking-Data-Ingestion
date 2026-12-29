# Decisions taken without asking, for the owner to review

Work done while the owner is away sometimes needs a choice that is theirs to make. Where it can be
undone, it is made and written here, newest first, instead of waiting. Each entry says what was
chosen, what was passed over, and how to change it. An entry leaves when the owner has ruled on
it; the ruling then lives where the thing itself is described.

| Date | Chosen | Passed over, and why | To change it |
|------|--------|----------------------|--------------|
| 2026-12-29 | New terms on a commitment ask only for the day of their first payment, and the usual day is read from it | Separate boxes for the day, the weekday, and the month, which could disagree with the first payment | `_edited_terms` in `src/obdi/analysis/commitments.py` |
| 2026-12-29 | Where no series shows a commitment's payment, This month counts one to the same payee near its day and within 3 per cent of its amount | Any payment to the payee: another purchase from the same shop would settle a bill. The cost is that a first price rise there reads "overdue", with the day the payee was paid beside it | `_state` in `src/obdi/analysis/this_month.py` |
| 2026-12-29 | The server looks for changes to the store every 20 seconds, and works the everyday pages out once two looks agree | Hooks on each writer, which every new writer would need; working out on the next visit, which is what took 17.7 s | `WARM_CHECK_SECONDS` in `src/obdi/cli.py` |
| 2026-12-29 | Where nothing shows whether a statement's balance includes the Spaces, the account asks for its own balance to be stated | Assuming one reading: a wrong guess would mark the account as adding up, or as broken, on no evidence | `SPACES_UNCLEAR` in `src/obdi/read/fetch_gaps.py` for the words; `src/obdi/verify/balance_meaning.py` for the rule |
| 2026-12-29 | On "Is any payment counted twice?", what obdi holds is a "transaction" and what an export prints is a "line" | One word for both, which left sentences such as "each row to a row of its own" | The sentences in `src/obdi/verify/exact_rule_measure.py` |
| 2026-12-29 | An empty account says "No bank feed has answered for it.", also where it is fed by files alone | Saying nothing for those: obdi cannot tell an account meant for files from one whose feed never worked until something is held | `AccountOverview.why_empty` in `src/obdi/read/overview.py` |
| 2026-12-29 | The check on GitHub's scheduled workflows (homelab-ansible, `roles/scheduled_workflows`) alerts when GitHub gives no answer, as well as when a run failed | Staying quiet without an answer: silence is how eighteen failed weeks were missed | The role's script; three tries are made before it counts as no answer |
| 2026-12-28 | An account fed by statements alone is asked for its next one after the same 45 days as every other account | Asking as soon as a closing day passes: a bank can take days to issue one, and Today would ask before it exists | `STALE_AGREEMENT_DAYS` in `src/obdi/read/overview.py`, which moves every account together |
| 2026-12-28 | An account with fewer than three statements, or a quarterly one, is never said to be due | Guessing a rhythm from two closings, which could be a coincidence | `cadence_of` in `src/obdi/verify/statement_span.py` |
| 2026-12-28 | 0.4.413 keeps its tag though it has no image, and 0.4.414 carries its changes | Moving the tag: a published tag that changes meaning is worse than a gap | Nothing to change; recorded so the gap is not a puzzle |
