# The redesign, slice by slice

The design itself is in `notes.md`, `inventory.md`, and the prototype pages beside this file, with
the owner's decisions of 2026-10-05 appended to `notes.md`. This file says what each remaining
slice builds, in an order where each can ship alone. Slice 1 (the trust model, the things-to-do
model, Today, the five-tab navigation) is built first and is not described again here.

## What holds for every slice

- **Trust is the organising idea**: how far can this account be trusted, and what would raise it.
  The rungs the code can establish: nothing held; held with nothing to check against; adds up to
  the balances the sources state (arithmetic, by obdi); locked in (accepted, by the owner).
  "Up to date" is where the bar stops short of today; "complete" cannot be proved, only gaps
  named; whether sources agree sits inside "adds up".
- **Things to do are how trust is raised.** One object, one row shape: what to do, which account,
  one line of why, its age, and the one control that does it. No to-do without a control.
- **Silence when fine**, with one muted line of evidence that opens to the detail. A reassurance
  or cross-reference on an old page is treated as debug logging: needed to act, evidence on
  demand, diagnostics, or deleted. `inventory.md` records each.
- **Behaviour is fixed**: no verdict, calculation, stored value, or route changes in a slice
  about presentation. Where a rule must change it is its own change, measured first.
- **Every first view is masked.** Values appear only after a deliberate press.
- **Each rebuilt page gets a budget** at 390 px (screens, and no line repeated more than twice)
  recorded with its measurement, and is photographed beside its prototype before release.
- **Old pages** stay reachable under More until their job has moved, then are retired with their
  routes redirected.

## Slice 2 - an account's page

Prototype: `pages/account-*.html`. The owner's complaint that started this: the page said
"3 gaps to fill" inside a fold and offered no way to upload.

1. Head: the name, the bank where a connection tells it, the reference as code, whether it is
   sent to the budgeting tool - one muted line.
2. The trust sentence in full ("Locked in to D1. Adds up to the bank's balances to D2. Nothing to
   check the last N weeks against."), prominent only where something is wrong.
3. The small timeline: the trust lane over one lane per source, on the shared 12-month scale,
   wanted files dashed. It is the small form of `/coverage-timeline?ref=`, which the owner said
   was "closer to what I was looking for"; it links to the full one.
4. This account's things to do, each with its control: upload the statements wanted (pre-scoped
   to the account and period where the upload flow allows), confirm a balance for a day (the
   existing "State a balance", worded as he suggested: "confirm today's balance"), find what
   stops it adding up, renew a connection, settle a flag.
5. **Locking in lives here and only here**, with the transactions it covers in view (decided: not
   from Today). Offered where the account adds up further than it is locked: say how many
   transactions and which months, let him show values first, and say what locking gives - a
   later change inside it is reported loudly and never applied quietly. A stretch tested only by
   what a statement lists cannot be locked yet (protection records a balance by date): offer it
   where the statement's balance and the balance by date coincide, and say why not otherwise.
6. The month's transactions, one line each; cleared is a mark on the line.
7. Five folds, no more: the bars and the full timeline; known balances (with the several-sources
   and disregard controls); locking in (history, and removing a lock); how this was checked
   (matching, statements by what they list, what the page does not check); rename or archive.
8. The page for an account that does not add up says what stops it once, with the one control,
   and does not open thirty-five balances by itself (today: 14.7 phone screens).
9. Widths: one column to 60rem; from there the state and to-dos beside the transactions. The
   layout between 60rem and 80rem was broken until v0.4.334; keep its tests.

Needs from the code: to-dos filtered by account (slice 1); the trust stretches per source lane
(from `coverage_timeline`); a pre-scoped upload link. Nothing here changes a rule.

## Slice 3 - Bring in

Prototype: `pages/bring-in-*.html`. It absorbs "What to fetch next" (`/gaps`, ten phone screens
and twenty forms) and the upload pages' entry points.

1. One upload target taking any statement (PDF) or export (CSV, QIF), several at once. Today
   these go through different doors: the first step is one page with both doors behind one
   control; matching a file to its account where the file does not say is the existing
   assignment step, asked only when needed.
2. The files wanted, **grouped by account** (decided; the bank's name is a secondary label where
   a connection gives it), each with its period, why, and its age, with the account's trust bar
   and statements lane above its list so the gap can be seen. "Set aside" (known gap, no longer
   provided, nothing to fetch, out of scope) is a quiet link on each, using `fetch_marks`.
3. After an upload: what it settled, in the trust sentence's terms ("Everyday card now adds up to
   10 September; it was 10 July"), what is newly lockable (a link to the account), what is still
   wanted, and anything it could not place.
4. Nothing wanted: the target, one line saying so, the evidence line.
5. `/gaps` must first be made true again: since v0.4.333 it still asks for files the listing
   rule made unnecessary (`fetch_gaps` does not read `statement_checks`). That is a rule-level
   fix and goes in first, with its own tests.

## Slice 4 - Connections, More, and Position

1. **Connections** (the owner's grouping): sources in - each bank connection and the aggregator,
   when each last answered, consent expiry, with Reconnect; destinations out - the budgeting
   tool, its verdict in one line, with its page behind it. Replaces the Connections and Actual
   tabs' first screens; their detail pages stay.
2. **More**: everything else in plain groups - accounts (declare, Spaces), decisions (review
   flags, categorise), checks, diagnostics. Each long diagnostic page (`/actual-history` 74
   phone screens, `/attempts` 34, `/period-reconciliation` 14, `/statements` 14, `/connections`
   11 as measured on 2026-10-05) is cut to a summary with the detail on request, one at a time,
   worst first.
3. **Position**: a figure is only as trustworthy as the least-trusted account in it. Beside the
   net figure: how many accounts it counts, the oldest "adds up to" date among them, and the
   accounts whose balance rests on nothing checked; the per-account list uses the trust bar.
   Twelve phone screens today.

## Where the slices and loose ends stand (read against the code at 0.4.393, 2026-12-24)

Read from the source and the tests, not from the live pages; nothing below was re-run. The
sections above and the list below are left as written, and this says where each stands.

Slices 2, 3, and 4 are built (0.4.339 to 0.4.343), with this residue:

- Slice 2, point 1 and slice 3, point 2: the bank's name is not shown, because no institution is
  recorded for an account. Presentation, once a source's stated name is carried.
- Slice 2, point 7: the account page has more than five folds (About this account, Expected, and
  Add by hand beside the five), and no test holds the count. Either the five is restated or the
  folds are merged; the owner's to say.
- Slice 3, point 5: `fetch_gaps` reads the listing rule for an account's own standing
  (`tests/read/test_fetch_gaps_listing_rule.py`). This note said that a main account with Spaces
  could still ask for a file that rule made unnecessary, because its whole-account standing is
  built without the statement checks. Measured for 0.4.414 over constructed households, not the
  real store: it does not. The days a statement tests are only ever tested where nothing held
  comes earlier, and a statement blind to Spaces states a balance for every day it lists, so there
  is nothing left to ask for. No rule changed.
- Done in 0.4.415, seen while measuring that: where no transfer to a Space is held, nothing shows
  whether a statement's balance includes the Space (`balance_meaning`, by design), so the account
  was asked for "a known balance" although it held a statement. It now says which is missing.

Of the loose ends below:

- Done: the three stale things to do for an account read by its own standing (0.4.338, 0.4.342);
  the age of "Confirm the balance for D" (`read/todo.py`, from the day named); the balance-only
  account on Today ("Its balance is stated by hand."); the rebuild's pause said once above the
  list; the two marked done in place.
- Done in 0.4.413: a statement-only account becomes "due", by the rhythm of the statements held
  (`overview.closings_awaited`). Not measured on the real store: an account still open whose
  bank issues no statement in a month with no transactions will be asked for one, and setting it
  aside is the answer to that. A quarterly or yearly statement is still never due.
- Measured on the real store on 2026-12-29, no rule change needed: an aggregator transaction whose
  id names a different feed payment is kept apart, and there is none. All 4,517 the aggregator
  listed carry the id of a feed payment and are held as one transaction with it, and no two
  transactions share an identity. "Is any payment counted twice?" counts both; a shared identity
  is a fault it names, and a pair held apart is only a count to be read there.
- Open, waiting on the read-model trigger: the account page's first load reads every feed
  artefact's payload (`tests/read/test_ledger_speed.py`, the faithful class).
- Done, "rows" in the reports: six in 0.4.415 and Identity health, the last, in 0.4.417, where
  what is held is a transaction and what an export prints is a line. Every page is now held to
  it by the page walk, in the states its invented store reaches. Still said, and not planned: a
  kept statement's masked shape, a rebuild's summary, the reasons a Space fold gives, the
  command line, and text written down before the change ("1 row gone" in a lock's record).
- Open, the owner's: "artefact" as a page word; whether to state a balance for the cash account
  and the credit union loan.

Left by 0.4.394 and 0.4.395 (2026-12-25), none of it read on the real store:

- Identity health (0.4.394) is four folds, and one that names a fault is served open. The open
  state is held by tests and has not been looked at in a browser.
- An alert already announced under the old wording is quoted once more in that wording when it
  resolves, since the announcement's text is kept with its key.
- The month names above the bars: from 0.4.395 the first, partial month is named only when
  28 of its days are in the window, so on most days the left edge carries no name. At 320 px
  Today's twelve names were wider than the axis; every other one is left out up to 384 px
  (0.4.397 set that at 352 px, where two days of the year still overlapped at 353; 0.4.398
  moved it to 360, which a wider typeface on a Linux runner still overflowed at 360 and 375;
  0.4.402 moved it to 384, held by `tests/pages/test_month_axis_fits.py` at eight widths). The strips on the account and Bring in
  pages, which name every other month at every width, were not measured at 320 px.
- Tests that depend on the day: the whole suite was run on the build host (2026-12-25) a day
  ahead, at 2026-12-31, 2027-01-01, 2027-02-28, and 2027-03-01, and on the weekly workflow's
  legs of a month, a quarter, a year, ten years, and the leap day of 2028. Four files failed
  and are held from 0.4.398. The weekly workflow was then run by hand on 0.4.398 and all ten
  of its legs passed, the first time since 2026-08-12 (run 51764277645): 11,735 tests each,
  with 705 skipped, because that workflow has no browser either (see the next item). The
  files repaired for the date (Recurring, the account terms) need no browser and did run.
  What no leg covers: any test that needs a browser, and a run that itself crosses midnight
  part-way through, other than the last hour of a year.
- **Tests that need a browser are skipped in every build.** The publish and clock-travel
  workflows install no browser, so the tests that measure a rendered page (706 skipped in the
  0.4.399 build) run only on a developer's machine, and in the release gate only when their
  own file changed. Earlier notes here and in the changelog said some of them "pass in the
  build"; they were never run there. From 0.4.400 a hand-run workflow
  (`.github/workflows/browser-tests.yml`) runs the suite with a browser and refuses a run in
  which those tests skipped. It does not gate a release. Its first run (51778673543, on
  0.4.400): 12,347 passed, 67 failed, none skipped for want of a browser. The laptop fails
  none of those and the build host five, so the runner's fonts move the page heights the
  budgets were measured with; gating on it now would refuse every release. What would make
  it a gate: one typeface the tests install and the pages are measured in, on every machine.
  Not done. From 0.4.401 the job names each failure, where the first run showed four. Its
  second run (51783049147, on 0.4.401), 67 failed again, by file: 38 month-axis (all at 360
  and 375 px; the switch moved to 384 px in 0.4.402 for it), 7 Actual page layout, 6 account
  page scale, 4 Recurring phone layout, 3 Bring in scale, 2 each This month, Entities, and
  the phone-layout sweep, 1 each accessibility, Coverage phone, and Connections/Position
  scale. Only the month-axis ones were looked at. Its third run (51788080737, on 0.4.402):
  29 failed, 12,402 passed; the month-axis file passes there at every width, and the other
  29 are the same ten files. Their cause is not known. "The runner's fonts" was the guess
  for all 67, and 38 of them were a fault in the page that the laptop's typeface hid; four
  of the 29 are a page scrolling sideways and name a month and the window chips, which may
  be the same family. From 0.4.403 the job prints the typeface it measures in. Next: read
  the 29 by assertion against that, before calling any of them the machine.
  Read (0.4.404). The typeface step printed an empty answer in its one run (51791755149: two
  names in one `fc-match` call), so the runner's face is still not known; it asks one name
  at a time now. The 29 were instead run on the laptop with every page set in a wider face
  (Verdana, by a scratch pytest plugin that is not in the tree): 21 of the 29 fail there
  too. By kind:
  - 4, an account page 331 px wide at 320 px with text at 200%: a window chip no narrower
    than its longest word. Fixed; held on any machine by the same page at 235%.
  - 4, the "Owed" link's reach 42 px: the hit area was the line plus an inset and a line's
    height is the typeface's. Fixed with a stated floor; the test measures the area.
  - 1, a link on Position that wraps onto two lines in a wider face and whose reach above
    and below its middle is then not a link. Reproduced in Verdana. Not fixed.
  - 13, page-height budgets (Recurring 4, Bring in 3, This month 2, Entities 2, Coverage 1,
    Connections 1): measured in the laptop's face and set a little above the measurement,
    so any wider face is over. All but Connections reproduce in Verdana. Whether a budget
    should hold across faces, and with how much room, is the owner's; nothing changed.
  - 7, the Actual page 323 to 329 px wide at 320 px with text enlarged. Did not reproduce
    in Verdana. Not understood.
  Also seen only in Verdana, which is wider than the runner's face: a date set not to wrap
  in the account page's verdict line (325 px), and `/checks` at 333 px with nothing
  reaching past the edge. Fixed in 0.4.415: on Checks it was one long word in a heading,
  wider than its line though not than the page's margins. The same two pages now have a test
  with their letters set apart, which widens any typeface; no other page is measured so.
  Run again on 0.4.404 (51813638984): 21 failed, 12,414 passed. The eight fixed pass there,
  with the two new tests; the 21 are the 13 budgets, the 7 on Actual, and the link on
  Position, each with the same figure as before. The runner measures in DejaVu Sans and
  DejaVu Serif. From 0.4.405 the plugin is in the tree (`tests/wider_face.py`, loaded with
  `-p wider_face`), so the next reading does not start from the runner.
  The link on Position (0.4.406) was a fault in every page and not a test's artefact: a tap
  link split over two lines was pressable on its words and a 16 px strip. A tap link is now
  one box. Passes under the plugin; not yet run on the runner. Ordinary prose links can
  still split and are left. That leaves 20 expected there: the 13 budgets and the 7 on
  Actual. Run on 0.4.406 (51821356401): 20 failed, those 20.
  The 7 on Actual (0.4.407) "did not reproduce" only because they were never measured: the
  tests write their page into the browser, which the plugin did not reach. It does now, and
  they reproduce. The cause was a confirmation tick-box whose sentence is bare text in its
  label, no narrower than its longest word; fixed. Not yet run on the runner. Looking for
  it also showed the navigation strip's labels printed over one another at 320 px with text
  at 200% in every typeface, which no test looked at; fixed, with a test. That leaves the
  13 budgets, which are not faults in a page and wait for the owner's ruling.
  Run on 0.4.407 (51825298829): 20 failed, not 13. Six on Actual still failed at 326 px:
  the tick-box was a part of it, and the rest was a step's time, fixed-width and set never
  to break, which the plugin had not shown because it left the fixed-width face alone. And
  the navigation test added in 0.4.407 failed at 320 px with ordinary text: "Connections"
  overran "Position" in the runner's face. Both fixed in 0.4.408 (the navigation is a
  wrapping row of tabs; the time breaks between day and hour when it must) and the plugin
  widens the fixed-width face too. Expected on the runner now: the 13 budgets. Not yet run.
  Run on 0.4.408 (51830298240): 19 failed. The seven Actual cases at 200% and the
  navigation test pass. The six extra were the 235% test added in 0.4.407, which on a
  machine with wide faces asks for more than the 200% the page is held to; from 0.4.409 it
  asks only about the tick-box and the step's time. Expected now: the 13 budgets. Three
  expectations of the runner were written before a run today and two were wrong, each
  because a case seen on the laptop was not read as the runner's case.
  Run on 0.4.409 (51833813080): 13 failed, 12,438 passed. The 13 are the budgets.
- **A full data volume stopped the live instance from 2026-12-27 to 2026-12-28.** The host's
  volume holds every stack's images and data, and reached 0 bytes available: the nightly
  backup failed first (03:20Z), the last cycle completed at 07:39Z, and then every page that
  opens the store answered "disk I/O error". The store passed its integrity check afterwards
  and a verified backup was taken. Most of the space was old images, which are the host's.
  obdi's own part was 4.68 GB inside the applier's container: a whole copy of the budget left
  behind by every request. Fixed in 0.4.410. What it showed, fixed in 0.4.411: `/healthz`
  answered "ok" from the serve loop alone; the disk alert counted root's reserve as room; and
  the alerts' state was rewritten in place, which a full volume leaves empty. Since:
  - Decided, and left as it is: an alert first sent while the volume is full is sent again each
    cycle until there is room to record it. That is a reminder every six hours of a stopped
    instance. The other way, holding the alert until it can be recorded, would silence the one
    alert the volume being full most needs.
  - Fixed in 0.4.412: a container killed in the middle of a request leaves its copy behind, and
    the next request removes any copy more than six hours old.
  - Fixed on the host, 2026-12-28 (homelab-ansible, `roles/docker_container_health`): an
    unhealthy container was only marked so. A check every five minutes now sends it to a phone.
    Seen passing there; a failure has been seen only on another machine's Docker. The applier
    and the scheduler have no health check of their own, so only a restart loop shows for them.
- `tests/read/test_ledger_speed.py::test_CardPage_CostsFewStatementsAndLittleTime` failed
  once in four parallel runs of the guards on 2026-12-25 (302 statements against a budget
  of 132). The guess written here, that another test reached the shared store first, was
  wrong. The Overview is held for a minute by the clock; on a busy machine the minute ended
  between the test's two loads. Measured: with the hold expired on every load the second one
  costs exactly 302, and held, 132. From 0.4.412 the harness holds that clock still.
- A transfer mark on Recurring was set not to wrap, so one naming an account with a long
  reference made the page 379 px wide at 320 px with text at 200%, in the laptop's own face.
  Found by measuring every destination at that size on the invented corpus; the sweep in
  `tests/cli/test_phone_layout.py` did not hold a mark that long. Fixed in 0.4.404.
- The two budgets in `tests/ingest/test_bring_in_scale.py` that were red wherever they ran
  were the calendar: the page lists one statement wanted for each month since an account's
  last, so over the same household it grew past its budget in early November 2026 with no
  change to the page (the test fails at the commit that wrote it, and passes at 2026-10-06
  on today's code). From 0.4.401 the file holds its clock to the day it was measured for.
- **Bring in grows by a line a month for every account whose statements stop arriving.**
  Measured over the invented household: 19 files wanted on 2026-10-06, 22 on 2026-12-25, 28
  by June 2027, 41 by June 2029, each its own line with its own "Set aside". An account
  nine months behind is nine lines saying one thing. A one-rule version to consider: past
  some run of consecutive statements for one account, show the oldest and fold the rest
  under a count and the span they cover. Not built: how he uses the list is his to say.
- A scheduled workflow that fails reaches nobody: clock-travel was red for eighteen weeks.
  From 0.4.401 the release script refuses to release while a scheduled workflow's latest
  completed run is anything but a success (`scripts/scheduled_runs.py`). That is loud only
  when somebody releases; a quiet month would still hide a red run for a month. From 2026-12-29
  the docker host asks every six hours and alerts the phone (`scheduled_workflows` in
  homelab-ansible). Its first run on the host passed; an alert from a red run has not been seen.
- On the build host five scale tests fail for that machine's default font
  (`tests/pages/test_account_page_scale.py`, `test_connections_position_scale.py`).
- A test server started as a separate process (`tests/cli/test_phone_layout.py`'s corpus)
  outlived its run on Linux: each whole-suite run on the build host left two or three alive.
  The harness ended on a stop signal without stopping its child; from 0.4.399 it stops it
  (`tests/cli/test_dev_harness.py`). Not yet seen: a whole-suite run on the build host leaving
  none, and the run's folders under its temporary volume are still left (about 3.5 GB each).
- A timing printed to two decimal places on a diagnostic page varies by run and has the shape
  of a figure, so it could meet a test that a figure is absent.
- The evidence paths the requirements cite are held to exist, and the six tests named to be
  defined. That a cited test asserts its requirement's own sentence was read for three rows
  only (FR-RECUR-01, EC-LEDGER-06, EC-LEDGER-09).
- Sizes at 390 px over the invented corpus. Declare an account was 3.5 screens and is 1.8
  with its glossary of kinds and its "add a window" fields folded (0.4.396, held by
  `tests/pages/test_declare_account_scale.py`). Accounts was 3.2 and is 2.7 with its second
  listing of undeclared accounts folded and two explanations said once (0.4.397, held less
  the account cards by `tests/pages/test_accounts_page_scale.py`). Position was 4.2 and is
  4.0 with what a left-out account means said once (0.4.397,
  `tests/pages/test_position_page_scale.py`).
- Position's remaining length is its content and, on the masked page, about three quarters of
  a screen of chart controls (window buttons, what the chart is drawn from, and a second
  "show values" button) for a chart the masked page does not draw. Folding them was
  considered and not done: a window button is one press to a chart today and would become
  two, which is the owner's trade to make. The paragraph on the provisional total was left
  as it is, since its wording is held word for word by `tests/cli/test_position_page.py`.
- An account card on Accounts says its verification in up to three sentences
  (`standing_lines`, shared with other pages), and the cards are what grows with a household;
  not looked at.

Of the roadmap at the end: "Everything known about an account" is built as the About this
account fold and the edit page's list (0.4.353, 0.4.355), except what is not a rate, a limit, a
date, or the parent. A provider's name, type, and currency for the account are shown from 0.4.420;
the issuer's name a statement prints and the statement's period are not (FR-READER-07). The Halifax to Lloyds capabilities are
not built and wait for the first real document; by hand, the bind box (0.4.393) joins a new
reference to a named account and a connection can be retired (0.4.392).

## Loose ends recorded so they are not lost

Seen on the real store the first time the rebuilt Today was read there (0.4.337, 2026-10-06):

- Three things to do are stale under the listing rule (0.4.333): "upload an earlier statement"
  for days a first statement now tests, and "a flagged transaction needs a known balance near
  this day" for an account whose one statement now adds up. `fetch_gaps` does not read
  `statement_checks`; fixing that is the first step of slice 3 and also corrects the headline's
  count.
- "Confirm the balance for D" shows an age taken from the account's first transaction ("over 4
  years ago" for a day 17 months back); the age must be from the day named.
- A declared balance-only account with no transactions (a mortgage) is missing from Today's
  account list; it should read "Its balance is stated by hand."
- While a rebuild runs every account row says "Paused while the rebuild runs."; one line above
  the list should say it once.

- (Done in 0.4.413.) Statement-only accounts never become "due" (`statement_awaited` needs
  transactions after the last balance).
- An aggregator transaction whose id names a different feed payment is kept apart and unmatched;
  a stale id from the aggregator could show as a duplicate.
- The main account's page still reads every source report for the account on each load
  (v0.4.336 speed work: 193 to 81 queries warm; the next cost is that read).
- "Artefact" as a page word is undecided.
- (Done after 0.4.354.) Today shows times in London's clock, not UTC: every page time goes through
  `page_times` (`PAGE_ZONE`), and the "All times are UTC" line is gone. The scheduler's own record,
  the Actual results lists, the fetch attempts and timeline, and a bank's stated transaction times
  still say UTC (marked Z or named) because they quote a source's own stamps as evidence.
- Whether to state a balance for the cash account and the credit union loan is the owner's.
- (Done after 0.4.352.) An archived account's own life begins at its stated opening day;
  before, a statement's printed period beginning earlier stretched the bar.

## Roadmap - not next, but queued

- **Halifax is migrating to Lloyds** (the owner, 2026-10-07). The accounts stay the same -
  sort codes, account numbers, and card numbers do not change - so the rule is that an account
  is its numbers, not the brand on the paper, and a brand change is never a new account. Three
  capabilities, each built from the first real document or feed that shows the change, not in
  advance: (1) a Halifax-layout statement printing "Lloyds" - the reader carries the second
  name (the `also_named` mechanism withdrawn in 0.4.355 was the right shape for this and the
  wrong one for Virgin Money, whose name was merely run together); (2) a statement on Lloyds'
  own template - a new reader filing to the same account, matched by the printed sort code
  and account number rather than the issuer; (3) the aggregator connection - a new consent
  under Lloyds with new provider account ids binds to the same canonical account by the same
  numbers, and the identity-health check says when a connection's account ids change rather
  than treating them as new accounts. Also: the names-found scan should recognise "Lloyds" as
  the same issuer family for these accounts once it appears.

- **Everything known about an account, on its page** (asked 2026-10-06; widened the same day
  from "interest rates" to all of it). A declared account already carries more than any page
  shows: its kind, parent, opened and closed dates with how they came to be known
  (`date_basis`), and its terms as dated windows - `LimitWindow` and `RateWindow` in
  `accounts.py`, stored in `declared_account_limits` and `declared_account_rates` with
  `window_from`/`window_to`, so a promotional rate that expires or a limit that changes is a
  sequence of windows. Sources state more again: statement readers lift the rate a document
  prints (`StatementReading.rates` - a credit union loan's rate in its label, a card's rates
  table), the issuer's name and account label, and the period; providers state product names,
  currencies, and identifiers (`keep-and-show-everything-a-source-states`). None of it reaches
  a page except the archive pill and the head line. The slice, in the spirit of the
  transaction's fold (0.4.350): a quiet "About this account" fold on the account page listing
  what is declared (each term window in date order, kind, figure, from, to, "current" marked;
  the dates and their basis; the parent) and, beside each, what the sources state - the rate a
  statement printed shown against the declared window it falls in, a difference named where
  they disagree, a fact a source states that nothing declares shown as "stated, not declared".
  Today says nothing unless a window ends within the next month or a source disagrees with a
  declaration. Masked: a rate or a limit is a term, not a balance, but still a figure, so sealed
  on a GET like every figure; names and dates are shown. Entry stays in the account's edit
  page, which should gain the same list so a window can be added where it is seen.
