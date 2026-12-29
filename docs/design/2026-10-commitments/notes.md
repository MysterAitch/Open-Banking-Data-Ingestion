# Commitments: recurring payments, transfers, and income

Status: first slice, a measurement. A detector (`src/obdi/recurring.py`) and a masked page
(`/recurring`, under More) show what can be found in the transactions already held. Nothing is
declared or stored. The owner reads the page over his real store and judges whether detection
is a good enough way in before a declaration side is built.

The owner's words: "it's time to start looking at the next phase - categorising transactions,
recording subscriptions/recurring transactions (payments/transfers, income, subscriptions,
etc.), setting up budgets ... I did find it useful to list individual subscriptions/payments
with their usual amount and the date taken as targets." One line per recurring thing ("Gas
£69/month @27th", "GitHub $48 annually"), never an aggregate.

## What the detector decides, and how

A series is the transactions, in any account, that share a payee shape and a direction (money
in, money out) and a currency, coming round on a regular cadence at least three times and
spanning at least four slots of that cadence (`recurring.MIN_SPAN_SLOTS`). The span was added
after the first measurement on the real store found "weekly, Tuesdays - 3 times over 2 weeks":
three occurrences in a fortnight are a coincidence, not a rhythm.

- **Payee shape.** `identity.normalise_description` (the normaliser the content key already
  uses: casefold, accents and punctuation removed, volatile fragments such as card tails and
  `REF` codes removed), then every word that holds a digit removed. A reference or mandate
  number is what changes between two sightings of one payee. A description that is nothing but
  digits has no shape and is left out. Two payees that share a word have different shapes and
  are never joined.
- **Which rows count.** Booked rows. Pending rows are left out (they will be replaced by their
  settlement) and so are void, folded, and reversed rows (history, not money).
- **Cadence in days** (weekly 7, fortnightly 14, four-weekly 28): every gap between occurrences
  is a whole number of periods within one day, and at least three quarters of the occurrences
  fall on one weekday.
- **Cadence in months** (monthly, quarterly every 3, yearly every 12): the usual day is the
  commonest day of the month (the lowest of two as common). Each occurrence is placed in the
  nearest month and must be within 4 days (monthly), 5 (quarterly), or 7 (yearly) of that day
  in that month. That is what lets a bill taken "on the 27th" be taken on the Monday after a
  weekend, and money in arrive on the Friday before. A 31st is clamped to a short month. Two
  occurrences in one slot are not a series.
- **Order matters.** Weekly, fortnightly, four-weekly, monthly, quarterly, yearly; the first
  that fits wins. A series of 28-day gaps is not monthly because the day of the month drifts out
  of tolerance within three occurrences.
- **Kind: who starts the payment.** Frequent is not the same as scheduled. A series is PULLED
  (the other side collects: Direct Debit, a card subscription, a card provider taking what is
  owed), SCHEDULED (the owner set it running: standing order, standing transfer), or a HABIT
  (the owner pays each time by choice: Sunday climbing and the clean air zone charge that goes
  with it). Decided by the stated type first, said as "by type: Direct Debit"; the words are
  `recurring._TYPE_WORDS`, taken from `stated_words.CODED_FIELDS` and read from the row's own
  raw (`stated_words.words_in`). Measured on a real store: the feed's `source` DIRECT_DEBIT and
  `sourceSubType` CARD_SUBSCRIPTION, the aggregator's `transaction_category` DIRECT_DEBIT. NOT
  measured: the aggregator's STANDING_ORDER (its documented word) and whatever the feed calls a
  standing order, so a standing order through the feed is told by shape and reads as pulled
  while it is steady. A card or faster payment says nothing about who started it. Where no type
  decides, the shape does ("by shape: ..."): a month-counted cadence is a payee collecting on its
  own day (steady amount: a subscription; varying amounts on one day of the month: a bill or a
  card provider's collection, which a habit does not keep to), except a transfer between the
  owner's own accounts, which is scheduled; a weekday rhythm is a habit, unless an unbroken run of
  one amount every second or fourth week. Rejected: calling every varying-amount series a habit
  (a card provider's collection varies and is pulled), and deciding by merchant name. Only
  pulled and scheduled series can be STOPPED or have MISSED slots; a habit is reported as
  "most Sundays - 38 of 52 weeks", never as missing a payment. When the types the occurrences
  state disagree the commoner wins.
- **A pulled payment can skip for a reason the store holds.** A card paid off has a nil minimum
  and no Direct Debit is taken; a utility's Direct Debit can fall or pause once the account is in
  credit. For a pulled series paid to a card account the pairing pass proved, a missed slot (or a
  slot since the last occurrence) is EXPLAINED, counted as neither missed nor stopped and marked
  "nothing was due", when the card's held statement for the cycle (the latest dated within 45
  days before the slot) closed at exactly nil. A slot with no such statement held is NOT explained:
  a statement not held cannot be told from one never issued. Unexplained slots are "not taken; no
  reason held". What is not built: (b) a changed Direct Debit amount is a change (a new window
  later), never a fault, and needs the series to carry amount windows rather than one usual
  amount; the utility case needs the utility account's balance or its statements read for a
  credit before a skip (the store holds no utility account); a counterparty found by the
  description matching a held card, where no pairing proved the transfer; "no statement fell
  due" as an explanation, which needs a card's statement cadence known and the gap proved to be
  absence and not a missing file; and a card in credit, which reads as unexplained until a
  measurement says it should not.
- **Missed slots.** At most a third of the slots between the first and last occurrence may be
  empty, and there must be at least four slots (so four occurrences unbroken, or three seen
  over four with one missed). A missed month is counted (`missed`) and does not break the
  series. Rejected: counting a span of three slots as enough (three weekly occurrences over two
  weeks), which is what the real store showed to be noise.
- **Amounts.** Amounts within 3% of one another are one cluster; the largest cluster is the
  usual amount (of two as large, the one seen first). The series is steady when that cluster
  holds at least half the amounts. It has changed when it is steady and the latest amount is
  more than 3% from the usual. The drift is a percentage; the page shows it masked because a
  percentage says how much, not how much money. A bill that differs every time is "varies", and
  has no change to report.
- **When the whole payee does not fit**, its occurrences are divided by exact amount and then
  by account and each part is tried again. That finds a fixed monthly charge among a payee's
  random purchases, and two subscriptions to one payee at different prices.
- **Transfers.** A proved pair (the pairing pass's `transfer_pairs`) is one series, reported
  under the account the money left, with the account it reached beside it; the arriving leg is
  not an occurrence. A leg the provider calls internal with no proved pair is marked a transfer
  and is a series like any other. Income is money in that is not a transfer.
- **Stopped.** The next expected date has passed by more than a grace (3 days weekly, 4
  fortnightly, 5 four-weekly, 7 monthly, 10 quarterly, 14 yearly), judged against the newest day
  the account holds, capped at today, so an account whose feed stopped arriving is not read as
  having cancelled everything.
- **Paid from another account.** A series belongs to a payee, not an account. A subscription
  normally paid from A and, in one month, from B is one series with that occurrence counted as
  paid from another account. It is never a missed month followed by a new series. The series
  reports the account it is paid from most (of two as common, the more recent), so a
  subscription that moved for good is one series with the later account.

### Measured

The large invented store (6,969 transactions, 412 proved pairs): reading the whole table takes
about 0.13 s and detecting about 0.06 s; the page is 0.37 s and issues 23 statements, which do
not grow with the store (`tests/test_recurring_speed.py`).

Found there, with the detector as it stands (grouping by payee across accounts): 12 series, 9
monthly and 3 weekly, over 7 accounts; 7 are income, none is a transfer, 8 stopped, none
changed. The first version of the detector, which grouped by account and payee, found 18 (15
monthly, 3 weekly; 12 income, 7 stopped, 5 changed). The six it lost are the invented store
using the same few generic payee names (a salary, a transfer to savings) in many accounts at
different times, which payee-wide grouping merges into a mixture that fits no rhythm. Dividing
by exact amount first, then account, recovers some and not all. The corpus is invented and its
payees are far fewer than a real store's, so this says the grouping choice has a cost where
names are generic; it says nothing about real data. That is the first thing to read on the real
store: whether a generic payee name ("SALARY", "TRANSFER", "STANDING ORDER") merges accounts.

### Known-answer scenarios held by tests

`tests/test_recurring.py` (30 scenarios): a 27th Direct Debit with two weekend shifts; yearly,
weekly, four-weekly, and quarterly; a price rise mid-series; a drift under 3%; a variable bill;
a missed month; stopped; not-yet-stopped; an account whose data ended in June; salary paid
early; a transfer pair; an unpaired transfer leg; two transfers between the same accounts; two
payees sharing a word; one subscription paid once from another account (one series, eight
occurrences, one other-account mark, not stopped); one that moved account for good; the same
payee taken twice a month from two accounts; noise; two-off repeats; a fixed charge among random
purchases. Setting the monthly tolerance to zero turns six of them red.

## What it cannot tell

- **A payee that changes name** (a bank rebrand, a processor prefix that appears one month) is
  two series, the first stopped.
- **Two subscriptions to one payee at the same price in one account** are one series with two
  occurrences in each slot, which fits nothing, so neither is found. The same price in two
  accounts is found, by the account split.
- **A variable bill** is found by its day but has no usual amount worth a target; it says
  "varies".
- **A payment taken in two parts on one day**, or a salary split across two accounts on one day,
  is two occurrences in a slot.
- **Fortnightly and four-weekly pay** is found only where it does not drift off its weekday.
- **A series shorter than three occurrences** (a new subscription, an annual one seen twice) is
  not found. Yearly needs three years. A subscription moved from monthly to yearly is therefore a
  stopped monthly series for two years, and says how many payments its payee took since and when
  (`Series.paid_since`, 0.4.417). Where the yearly payment falls on the monthly one's own day it is
  read first as a changed price, then, once the next month brings nothing, as changed and stopped.
  A yearly series that becomes monthly is two series, the first stopped and the second running.
- **Currency.** A subscription billed in another currency has a sterling amount that moves with
  the exchange rate. From 0.4.420 a series is judged by the charge the payee set
  (`ingest.foreign_charge`) where the bank's feed states one: a Starling item in sterling carries
  it as `sourceAmount`. Where no source states it as a field the detector still sees only the
  sterling, and calls a rate-driven series "varies", or "changed" if it happened to cluster. The
  card statement PDF parser appends the statement's "15.00 EUR @ 1.17" line to the description as
  text, which is not read back; no foreign amount has been seen in a TrueLayer record.
- **Whether a commitment is the same as it was last year** (a changed tier) is not modelled:
  see "Commitments evolve".

## Open decisions for the declaration side

1. **Is a commitment's identity the payee alone, or payee plus account?** The owner's case
   ("normally paid from account A, this month from B, which is not overdue") says the payee,
   with the account as the usual place, and the detector now groups that way. The measurement
   above shows the cost: a generic payee name in many accounts merges them. A payee entity
   (see "Display text is a layer") with the owner's confirmation separates the two properly;
   until then, payee plus an amount or account split is the fallback. Decision wanted.
2. **Is income in the same list?** Detected the same way and marked, as is a transfer. A
   single list with marks keeps "what recurs" in one place; income and outgoings answer
   different questions (what is coming in, what is committed). Decision wanted: one list with
   a filter, or two lists. The page's summary already counts them apart.
3. **What a declaration records.** The usual amount and day as targets, the account usually paid
   from, and the payee entity, as dated windows (below). Whether confirming a detected series
   copies its history as the first window, or starts empty.
4. **Does a transfer pair appear under the leaving account only,** as now, or under both.
5. **A stopped series** needs an answer a person can give: ended on purpose, or expected and
   missing. Declared state, not inference.

## Display text is a layer

A payee has one human name over the variants each source prints (case, truncation, references,
a processor prefix). The entity holds the human name; every source text stays kept and is shown
in the transaction's fold, with any location or address a feed gives. A commitment points at the
entity, not a string. The detector's payee shape is a stand-in for the entity: a normalised
string is the identity until a person confirms or merges. This is also what repairs "a payee
that changes name": two shapes pointed at one entity.

## Two facets

- **Backward**: what happened. Series found, drift, categories applied.
- **Forward**: what is expected. Confirmed commitments with next dates, future-dated
  transactions, inferences from trends.

Each fact carries its basis: declared (a person said so), seen (it is in the transactions), or
inferred (the detector or a model concluded it). No page mixes the two facets unlabelled. This
slice is entirely backward and inferred; "next expected" is computed and kept off the page for
now except through stopped.

## obdi is the master record

Commitments, entities, categories, and targets are obdi's declared and derived state. Actual,
YNAB, or any other tool receives a generated projection of it, and nothing a person decides
lives there. A change of tool loses nothing.

## Local models

A local language model and traditional pattern recognition run inside obdi's own processes,
with raw multi-account access (no payee, amount, or balance leaves the machine). First uses:
proposing a display name and a category for a payee shape, and spotting outliers and
cross-account continuations (a subscription that moved account; a payee that changed name).
Every output is a suggestion carrying its basis until a person confirms it. The connector is
its own slice and is not built here.

## Commitments evolve

A commitment's terms (amount, the currency it is billed in, cadence, day) are dated windows, the
same model as a declared account's rate and limit windows (`RateWindow` and `LimitWindow` in
`src/obdi/accounts.py`). A price rise, a tier change (x a month, then y a month, then z a year,
as car insurance does), or a move to yearly is a new window and the history stays. A
subscription billed in USD or EUR has its foreign amount as the constant where a source states
one, and a sterling amount that varies with the exchange rate: such a series is "varies with the
exchange rate", not "changed", which the detector says where the feed states the charge.
`Series.changed` is the seed of a window boundary: the date of the step is what a declaration
records (`Series.latest_from`).

## A bank's category is evidence

Starling states a category per row. It is shown with its basis ("the bank says") and offered as
a suggestion, never applied as truth. A rule or a person's confirmation outranks it. Where the
bank's category and obdi's disagree, the row says so.

## Splits

A transaction may be split into parts that sum to its amount, each with a category and a note.
The split is declared state on the transaction and never alters the source row. The ledger row
marks a split and its fold lists the parts. The projection to Actual sends a split transaction.
A split whose parts do not sum to the amount is refused where it is made.

## Sending categories to Actual: measured, designed, and the first slice built (0.4.428)

MEASURED on the pinned library (26.10.0), one temporary offline budget, 2026-12-29:

| What was done | What Actual did |
|---|---|
| Import a new row with a category | Kept it |
| Import the same id again with another category | Kept the FIRST; nothing says so |
| Import the same id again with a category, the row having none | Filled it |
| Update an existing row's category | Changed it |
| Update an existing row with parts | Made it a split; the account's balance did not move |
| Import a new row with parts | Made a split |
| Import an existing row again with parts, or a split row again without | Ignored; the row stayed as it was |
| Create a group or a category whose name exists | Refused; a category's name ignores case |
| Update a RECONCILED row's category or parts | Changed it, as any other row |
| Update a split's parts | Replaced them; the balance did not move |
| Set a category on a split's parent | Ignored; the parts keep theirs |
| Remove a split's parts | THE BALANCE LOST THE WHOLE AMOUNT; the row stays a split of nothing |
| Give parts that do not add up | The balance counted the parts and not the row |
| Set a category on a leg of a transfer | Ignored |
| Give parts to a leg of a transfer | THE LINK WAS BROKEN, and a row per part appeared in the other account |
| Link a split row as a transfer | A FURTHER ROW APPEARED in the other account |
| Delete the last part of a split of one | The row became an ordinary one; its balance, note, and cleared mark did not move |

So a category added to the ordinary push would fill gaps and never correct one, silently. Three
of these change money without an error, so the applier refuses them itself whatever it is sent:
parts that do not add up to the row, no parts, and any change to a leg of a transfer. A split
obdi no longer has becomes one part of the whole amount, which keeps the balance, and then an
ordinary row. A push refuses to link a split row, whoever split it.

DESIGNED, in two slices:

1. **Categories and splits as declared.** A request of its own kind, made by a press and never by
   the schedule: the scheduled push promises that a value already in Actual wins, and it runs with
   nobody watching. The press says how many rows would change, which only a reading of the budget
   can tell, so the audit compares categories first and the press is offered on its answer, with
   that count as the ceiling, as the alignment does. Each row is found by its imported id, updated
   only where it differs, and read back. Categories go in a group named for obdi; a category the
   owner made by hand in another group is left alone.
2. **A category per commitment**, named with its amount and day as the owner's own budget was. The
   name changes when the price does, so the category must be found by something other than its
   name, which needs a binding kept as an account's is.

The request takes a NEW envelope version. An applier before 0.4.428 reads a kind it does not know
as a push, so one handed this request under version 3 would import instead of refusing it.

Slice 1 AS BUILT differs in two ways. The count is a request of its own and not part of the audit,
so an audit stays a question about rows and balances. And a row carrying a category the owner set
by hand in Actual takes obdi's, counted beforehand as such; only where obdi has no category is
theirs left. `applier/categories.request.json` is one request both languages are tested on.

Rejected: adding the category to the push's rows (above); sending the bank's own category where
the owner has none, since a bank's category is evidence and would arrive looking like a decision.

## R1 as built: confirming a series (schema 29)

Declared tables `commitments` and `commitment_windows` (a window per price, one open at most) and
`series_dismissals`; kept across the rebuild, counted in `Store.irreplaceable()`. The Recurring
page carries, on every line, a press that confirms it (`analysis/commitments.py`):

- **Confirm** copies the series' history as the first window (usual amount, cadence, usual day or
  weekday, the fit's tolerance, from the first sighting), name pre-filled from the series. A stopped
  series is asked once, "ended, or missing?": Ended closes the window at the last occurrence,
  Missing leaves it open so a later "This month" can call it overdue.
- **A commitment finds its series again** by the entity its payee was gathered under or the name
  key it was confirmed under, plus account, direction, currency, and cadence; two products to one
  payee go to the commitment of the nearest amount.
- **Price changed to X from D**: the open window is compared with the newest payments (not with the
  series' usual amount, which becomes the new price and silences the detector's own "changed");
  the press closes the old window the day before D and opens the new one. D is the first day of the
  run of newest payments at that amount (`Series.latest_from`).
- **Not a commitment** folds the line into a closed fold at the foot of the page and the page says
  "N found: A confirmed, D not a commitment, T still to look at". The precision the plan asks for
  is D over N, read from that line. A table and not a preference, because a dismissal must follow
  the payee into an entity and a preference name is one string.
- **Presses are on the masked page.** A press carries no value; it names its line by a reference
  made from what the masked page already shows (account, cadence and day, kind, first sighting),
  never the payee or an amount, since a hash holding an amount can be run against every plausible
  amount. A press is answered masked unless the page pressed on was shown.

Measured on the large invented store and the three synthetic worlds (18, 4, 4, 4 series): the
series found are identical to the tree before this change; confirming every series through the
store keeps 18, 4, 4, 4 commitments with one window each and a second read matches every one. The
page's statement budget moved 29 to 31 (one select for commitments with their windows, one for
dismissals); the phone layout allowance for the all-folds-open page moved from four screens to five.

Not done: nothing is measured on the real store (the owner's sitting is the measurement); a page
of commitments (a confirmed line links to nothing); editing a window or a name from the page (the
store can); a "one-off" answer to a price offer; the dismissal covers every amount of a payee on
one cadence, so a merged pair of products dismissed together is one answer.

Rejected: matching a commitment by (name, account) alone (loses it when the name is gathered into
an entity, and cannot tell two products apart); a full-width button for each press (5,907 px for
thirty lines against a 3,376 px budget).

## Position as built: held, owed, committed, free (roadmap item 3)

One section on the existing Position page (no second page), `analysis/free_position.py` beside
`pages/web_position._free_section`, wired by `WebConfig.free_data`. Per live (unarchived) account
and in total:

- HELD is the position balance; its basis is the newest known balance it was tested against
  (`AccountPosition.anchor_basis/anchor_day`): "stated by you on D", "statement to D", "feed N days
  ago", then ", and the transactions to D" if rows run past it. No balance: "not known since D"
  (the first row) and why, and no free figure.
- OWED is a card's or loan's negative balance. What is a card is a word match on the declared kind
  ("card", "loan", "mortgage", "credit"), because a balance's sign cannot tell an overdraft from a
  card.
- COMMITTED is the sum of confirmed outgoing commitments (open window) whose next due day
  (`next_due`: cadence, usual day, first day for the phase of a day-counted cadence) falls strictly
  before the next income. The next income is the earliest next day of the confirmed incoming
  commitments into the account; if none, the detector's next expected income there, said so ("No
  income is confirmed; the next expected by rhythm is D."); if neither, a sentence saying there is
  no income to count to and no free figure. A card is counted to the earliest income across the
  household.
- FREE is held less committed. A card's is limit less owed where a limit is handed in; nothing
  declares a limit yet, so it says "No limit declared."
- Totals count only the accounts each figure was made for and say "counting N of M accounts. K left
  out: why".
- Masked GET: labels, bases, counts, dates, and sentences are real; every amount is the sealed
  token and each payee name is masked. Direction words ("in credit", "short by") show, as on the
  rest of the page.

Measured (invented household of `tests/free_position_world.py`, answers decided before the first
run): the gas due before the salary is the only commitment counted (120.00 of 1,000.00, free
880.00); the gym after it is not; one falling on the income's own day is not; an ended window is
not. With the salary unconfirmed the page says so and uses the rhythm's date. Page at 390 px,
values masked: 2,285 px before, 2,637 px after (+352 px, the totals open and each account's four
figures folded), no sideways scroll. Statements over the large invented store (6,969
transactions): 802 for a GET with no commitment confirmed (801 before this; the one addition is
the commitments select), 817 with an outgoing commitment and no confirmed income (the detector is
read once, only then); 1.2 s and 2.1 s.

Not done or not proven: the owner's own reckoning for a month (nothing here has been compared with
it, and no real store was read); a commitment already paid this cycle is counted again until its
payment reaches the balance; a late detected income is counted to today; a card's own commitments
do not reduce its free figure (the spec's limit less owed); no way yet to declare a card limit, so
"no limit declared" is always said; a commitment whose cadence or day cannot be placed is counted
as "could not be placed" and left out; the second and later windows of a commitment are not
consulted (only the open one); transfers between the household's own accounts are not special-cased.

Found on merging R1: its tests called `import_file` and `rebuild_from_raw` directly, which the
main line had moved behind `tests/landing.py` (they need `finishers`); three test files now use the
wrapper.

Rejected: reading the detector on every GET (a whole-table detection to say nothing when incomes
are confirmed), and a figure that dashes when it cannot be made.

## This month as built: the forward calendar (roadmap item 4)

`/this-month`: `analysis/this_month.py` (the record and the states), `pages/web_this_month.py` (the
page), wired by `WebConfig.this_month_data` and `this_month_note`, both read from one held value
(`month_memo` in `cli.py`: the held position, the commitments, the detector's series, and
Position's own `FreeFigures`).

- CALENDAR: every confirmed commitment's due days in the month, over every window that overlaps it
  (`free_position.due_days`, which asks `next_due` repeatedly, so the calendar and Position place a
  payment on the same day), grouped by day, with name, account, amount, and state. Incomes are the
  same lines, said "expected / received / late". A commitment whose last window closed in the month
  is marked ENDED on that day and not counted. The month ahead is a view (`?month=next`, or a field
  on the POST that shows values) and goes no further.
- STATE of a due day is read from `Series.seen_days` (new: the days of the newest ten occurrences,
  set by `commitments.match_series`), not from the detector's `stopped`: PAID if a payment was seen
  within the window's tolerance of the day; DUE until the day plus tolerance passes; OVERDUE after,
  but only where the account's transactions (`rows_through`) reach past that deadline, else DUE
  with the sentence saying the account's rows stop earlier (trust: absence of a row is not absence
  of a payment). A commitment with no matching series at all is OVERDUE once past, saying so.
  NOT TAKEN (a fifth state) is a pulled series whose card owed nothing for the cycle
  (`Series.explained`, not stopped, the slot at or after `next_expected`); it is not counted overdue.
- FUNDED is Position's `AccountFigures`, not recomputed: "Holds H; C leaves before D. Funded until
  the next income on D." or "Short by X before D." Judged accounts are those leaving an open
  outgoing commitment, and a card only where a limit is declared (a declared limit window is read
since "Goals as built"; until then none could be). An account whose
  figure cannot be made says so and the headline says "N accounts cannot be judged" instead of
  "all accounts funded". An overdue commitment on an account is not in "what leaves" (Position
  counts from today); the page says so beside the account.
- HEADLINE: "N commitments this month: P paid, D due, O overdue; all accounts funded" or "...;
  <account> short by X before D". N counts due days, so a weekly commitment counts four or five.
- TODAY: one quiet line under the lock line, only where something is overdue or an account is short
  ("Bills is short before D; 1 commitment overdue. See this month"), never an amount.
- MASKED GET: days, states, counts, account names, and "short before D" show; payee names are
  masked text and every amount is the sealed token. The month query holds no value.
- RECEIVABLES and GOALS: `_receivables_section` and `_goals_section` were built empty. Goals are
  filled since "Goals as built" (as a "Towards goals" list beside the calendar and not as days of
  it, which corrects the footnote's first promise); receivables are still empty.

Where it lives in the navigation: under More, not a sixth tab. The strip is a five-column grid
whose test (`test_phone_layout`) holds one row of whole labels at 360 and 390 px; six columns were
not measured to fit "Connections". The decision whether it replaces a tab (Bring in and Connections
are the less daily) is the owner's; until then Today's line is the way in when it matters.
Deviations from the brief, for the owner to rule on: payee names are masked rather than shown on the
masked GET (a payee is private everywhere else); the funded sentence says "until the next income"
and not "for the month", since that is what is compared; NOT TAKEN is a fifth state.

Measured (invented household of `tests/this_month_world.py`, clock pinned to 2026-09-15, answers
decided before the first run): 3 commitments, 1 paid (the 3rd), 1 due (the 20th), 1 overdue (the
5th); salary expected the 25th; Everyday 1,000.00 less 45.00 leaving before the salary is funded;
a second account holding 50.00 against 80.00 is short by 30.00 before the 25th. Over the large
invented store: 824 statements for a first GET with no commitment, 839 with one (the detector
once), 14 once held, the month ahead 14, and Today gains 14 (57 to 71). Page at 390 px, thirty
commitments in five accounts: 3,188 px masked and 3,193 shown, no sideways scroll.

Not done or not proven: no real store was read, so the page has not been compared with the owner's
own reckoning; `explained` cannot tell an old explained slot from a trailing one when a series has
both; a commitment confirmed with no payment ever seen is called overdue once past; Today's line
reads the held month, so it is as fresh as the position's memo key; the recurring detector runs
whole-table on the first GET after any change (about 15 statements and a little time on the large
store, not the 800 of the position); no weekly commitment's phase was tried across a window change.

## R3 as built: ownership, legs, the bills space, and money owed back (schema 31)

Three commits, each gated: A ownership, B legs and the space's sum, C receivables.

**A. Ownership** (`ingest/ownership_records.py`, `analysis/ownership.py`, table `account_owners`). An
account's owners are declared as whole percentages adding to 100 with the owner entity (role
`owner`, made on first use, called "Me") among them. No row is the default of "mine alone"
(`ownership.share_of` is the one place that is decided). `free_position` scales held, owed,
committed, and free by the owner's share and the held basis leads with "your half of the balance"
(`share_words`: half, quarter, three quarters, else "40%"). The form is the About fold of the
account page, posting `/account-ownership`; it declares the owner and one co-owner by name (an
entity made empty if the name is new). Percentages are not money, so the masked page says them; the
co-owner's name is masked there. Refused: 0 or 100 for a joint account, shares not adding to 100,
the owner not among the owners, an account the store does not hold.

**B. Legs** (`commitment_records.Leg`, `analysis/flows.py`, table `commitment_legs`). A leg has an end
each (a held account or an entity), an amount or a share of the window, a day and whether it falls in
the month before, and a tolerance (default nil: "by the 30th"). Held at one end only: incoming or
outgoing; at both: a move between accounts (a stash into a space); at neither: external, never an
instance, so never checked or reported. The matcher reuses `due_days`, the detector's
`CHANGE_PERCENT` as the amount window, and the detector's own naming (`recurring.Mover`, built
beside the series in `recurring_data`): the transaction is on the leg's held account, moves the
leg's way, and is to or from the leg's entity (or, for a stash, is the confirmed transfer to the
other account). It may be up to 14 days early and up to 7 after the tolerance; one transaction meets
one leg, the nearest in time first. A leg is pending until its day and tolerance pass and missing
after, but only where the account's rows reach past that day; an entity the detector has never
gathered a name under (or that is gone) is said, not a crash.
The space's need is the stash of the draw-downs still to come: this month until the 25th, then
NEXT month alone (the first run of worked example C showed that adding this month's remainder asks
the space for two months at once). Today's line (sealed amounts, silent when funded), This month's
"Spaces to fund" and "Not happened", and the account page's Expected fold with the surplus all read
`FlowReading`, made once with the month inputs (`month_memo`).

**C. Money owed back** (`ingest/receivable_records.py`, `analysis/receivable_press.py`, table
`receivables`). One press on a ledger row declares "owed by <name>" with an optional label, an amount
smaller than the payment, and a day; the fields are typed once in a fold above the rows and every
eligible row's button submits them (a form per row would have added a form to every row of a month).
The entity is looked up by name and made empty if new, with the answer saying a transfer cannot
close it until payments from it are gathered under it. It is met by money IN from that entity within
the amount window on or after the expense, oldest first (`settle_receivables`), never by a
transaction a leg already used. Closing by hand takes "written off" or "received elsewhere" and a
reason, both kept. Whether a transfer met it is DERIVED on every read and not stored (the repository's
rule for derived state: a stored match goes stale under a rebuild); the stored closing is the owner's
only. "Owed to you" is on This month and Position (all open, legs and transactions alike) and on
Today only once past the expected day. The label's year is reported as "<label> this year: £N, of
which £M reimbursed, £K owed" (and written off, when any).

Measured on the large invented store (6,969 transactions, one commitment with two legs and one
receivable declared): /this-month first GET 848 statements in 3.0 s, held 17; the one incoming leg
read as missing once and the receivable stayed open; the other leg instances were pending because the
account's rows do not reach past their days. The account page gained two selects (130 -> 132 on the
card page). The worked examples (the three-leg rent, the reclaimable coffee) are tests with answers
written before the first run.

NOT DONE OR NOT PROVEN: no form declares legs, so they exist only through the store; no real store
was read and the space's computed need has not been set against what the owner actually transfers
(the plan's measurement); an unpaired stash between two held accounts is never met (a pair or a stated
account identifier is needed) and reads as missing; a leg has no end date of its own and follows its
commitment; the surplus is shown above the month's need, not above a month of float (plan question 8);
a transaction on a joint account is not attributed to either owner; the ledger row says what was
declared, never that it is still open (the matcher is not run on a ledger page); the label is on the
receivable only (from 0.4.429 a payment carries labels of its own, `ingest/label_records.py`); only two owners can be declared
from the page; the owner's share of a card's limit and of a space's balance is scaled like any
account's but no case of either was tried.

Rejected: a second detector for legs; storing the match of a receivable; a form per ledger row; an
amount in the answer to a press; counting a space's need for two months at once.

## Goals as built: debts to clear, funds to build, savings (roadmap item 5, schema 30)

Built 2026-10-08. A declared `goals` table (`ingest/goal_records.py`, `Store.declare_goal`,
`edit_goal`, `remove_goal`, `goals`), kept across the rebuild and counted by `irreplaceable()`;
progress in `analysis/goals.py`; the page `/goals` under More (`pages/web_goals.py`); wired by
`WebConfig.goals_data` and `goals_act`.

- KINDS. CLEAR a debt (target nil, measured against what was owed when declared), BUILD a fund
  (held against an amount), SAVE for a thing (an amount by a date, counted from nothing at the
  declaration, since what the account already held is not the owner's effort). The goal stores the
  day declared and the balance it started from, so a later edit of the target moves the end of
  the line and not its start.
- THE LINE is whole calendar months and pence (`amount * elapsed // total`), the amortisation of
  worked example A made general. Ahead is on or above it ("ahead by nil" is on it); no date, or
  an unknown balance, gives no stance and says why. The monthly rate needed from now is shown
  beside this month's step along the line, because catching up is the owner's choice.
- SEVERAL GOALS ON ONE ACCOUNT are funded in the order declared.
- A DEBT cannot be declared on an account whose owed balance is not known or is nil (nothing to
  measure against); a fund can, and then has no stance.
- PRESSES add, change, and remove; answered masked unless the page pressed on was shown. The
  change form never carries an amount. The masked GET shows names, kinds, accounts, dates, and the
  words ahead and behind, and no amount.
- THIS MONTH shows "N towards <goal> ahead/behind" for each dated goal, and Position says "and N
  towards goals this month" beside the totals, in neither committed nor free: a goal is the owner's
  choice and a commitment is an obligation.
- A CARD'S DECLARED LIMIT (the account edit page already kept limit windows) is read by Position:
  free is the limit in force today less what is owed, and a card with none in force says "No limit
  declared." This also lets This month judge a card.

Measured (invented worlds, answers decided first, clock pinned to 2026-09-15): a card owing 300.00
that owed 500.00 two months before a date four months out is 200.00 cleared of 500.00, 33.34 ahead
of a line of 166.66, with 75.00 a month needed and 83.34 this month's step; a fund of 400.00 of
1,000.00 with no date has no stance; a saving of 1,200.00 declared four months into twelve is
ahead by 0.00 with 400.00 held and behind by 100.00 with 300.00, its share 100.00 either way.
(The first reckoning of the debt's figures in whole pounds gave 34.00 and 84.00 and was wrong by
the pence the floor division drops.) A card with 500.00 owed and a 2,000.00 limit is 1,500.00
free. Over the large invented store the Goals page is 810 statements first and 18 held, with no
statement per goal; Position 804 and This month 16, held. Goals page at 390 px, twelve goals in
five accounts: 3,276 px masked and 3,366 shown, no sideways scroll.

Not done or not proven: nothing was read from the real store, so no real goal has been declared
or compared with the owner's own reckoning. The household funding stance of section 3 ("behind
until the debt is clear") is not derived from the goals; nothing consumes it until R4. Goals are not
in the exported declared files (nor are commitments). A goal cannot be moved to another account by
the edit form, and interest on a debt is not projected. A declared limit window that exists but
does not cover today reads as "No limit declared."; an overdraft limit on a current account is not
read. The large-store test cache is keyed on the corpus text and the schema number alone, so two
working copies that both take schema 30 for different tables share one cached store and the later
fails with "no such table"; found here, not fixed.

Rejected: requiring the store to hold a declaration for a goal's account (an account that only ever
held rows has none, and the large store's accounts are such); a day-count line (404.38 where the
owner reckons 400.00); folding goals' share into committed (an account would look short for
something never agreed to).

## Measured on the real store (counts only, read from the page after each deploy)

| Version | Recurring series | Kinds (pulled / scheduled / habit) | Payments / transfers / incomes | Stopped (over a year) | Changed | Entities: names / proposals / covered / too broad |
|---|---|---|---|---|---|---|
| 0.4.356 | 77 | - | 58 / 11 / 8 | 44 | 4 | - |
| 0.4.357 (four-slot rule, kinds) | 61 | 52 / 8 / 1 | 50 / 7 / 4 | 31 (20) | 4 | - |
| 0.4.359 (Entities page) | 61 | 52 / 8 / 1 | 50 / 7 / 4 | 31 (20) | 4 | 1,335 / 181 / 529 / 6 groups of 80 |
| 0.4.361 (counterparty-first shape; a fault) | 61 | 53 / 8 / 0 | 46 / 7 / 8 | 36 (17) | 4 | 872 / 98 / 263 / 1 of 10 |
| 0.4.365 (shape from the description; account-first split; rules) | 63 | 54 / 8 / 1 | 51 / 7 / 5 | 31 (19) | 5 | 1,297 / 158 / 830 / 0 |
| 0.4.366 (fused word keeps its letters IN THE KEY - a fault; one rule per proposal) | 70 | 61 / 8 / 1 | 58 / 7 / 5 | 36 (20) | 5 | 1,326 / 186 / 699 / 6 groups of 89 |
| 0.4.367 (key reverted; common by position; function words) | 63 | 54 / 8 / 1 | 51 / 7 / 5 | 31 (19) | 5 | 1,297 / 185 / 776 / 2 groups of 20 |
| 0.4.369 (R2c: the stated party names a row; the learned link joins) | 62 | 54 / 8 / 0 | 47 / 7 / 8 | 36 (17) | 4 | 867 (777 stated, 90 description, 34 rows linked) / 99 / 298 / 0 |
| 0.4.371 (exact-match rung; both dates; per-kind fit) | 62 | 54 / 8 / 0 | 47 / 7 / 8 | 36 (17) | 4 | 866 (777 stated, 89 description, 34 linked, 17 exact) / 99 / 297 / 0 |
| 0.4.382 (party account and id on the row; the ladder reads them) | 63 | 54 / 9 scheduled / 0 habit | 48 / 8 / 7 | 38 (18) | 4 | 972 (45 account, 651 source id, 207 stated, 69 description, 210 linked, 54 exact) |
| 0.4.383 (learned-rule rung, SUPPORT 2, CONFIDENCE 300; branches grouped) | 63 | 54 / 9 scheduled / 0 habit | 48 / 8 / 7 | 38 (18) | 4 | 967 (45 account, 651 source id, 207 stated, 64 description; 9,195 transactions identified and 7 inferred; 210 linked) |
| 0.4.386 (the rules shown with their settings) | 63 | 54 / 9 scheduled / 0 habit | 48 / 8 / 7 | 38 (18) | 4 | 967 (as 383; 7 inferred); at the defaults 118 rules apply, 0 offered unticked, 49 openings shared by two parties |
| 0.4.390 (one population; channel phrases are methods; branch labels; inferred links kept) | 63 | 54 / 9 scheduled / 0 habit | 48 / 8 / 7 | 38 (18) | 4 | 963 (45 account, 651 source id, 206 stated, 61 description); 7,511 rows carry an identifier of their own, 11 inferred; 117 rules apply, 0 offered, 49 openings shared; 0 confirmations |
| Next release (party account and id on the row; the ladder reads them; own accounts named "your <account>"): PREDICTED, NOT MEASURED | about 62 | 54 / 8 / 0 to 1 | about 47 / 7 / 8 | about 36 (17), falling if the habit returns | 4 | names fall where one person was paid under several spellings and rise where people share a stated name; the net on mostly card spending is small |

0.4.383 on the real store: the learned rule reached 7 transactions and retired 5 description
names (69 to 64); nothing on Recurring moved, so the habit is still not reached by this rung at
the default settings. 0.4.386 showed why: 118 rules are learned and every one clears CONFIDENCE
300 (the store holds some 9,000 identified rows to test against), yet only 7 description-only
rows open as any rule does. The rules are plentiful and the statement descriptions do not share
their openings; raising or lowering the thresholds cannot change that. The join the habit needs
is between two vocabularies, which only the owner's Keep with the right opening, a declared
"begins with" rule, or a merge supplies.

0.4.390 on the real store: the channel phrases retired four names (967 to 963; description
names 64 to 61, stated 207 to 206) and the rules' population fix moved the head's count from
9,195 (every named row) to 7,511 (rows carrying an identifier of their own); inferred rows rose
from 7 to 11 and applied rules fell by one (118 to 117), both from the method words changing
what an opening is. Recurring did not move. Confirmations are 0, as predicted: no second source
has yet overlapped a row the rule named. The phrase groups themselves (www, visa purchase,
zettle, paypal-prefixed, first payment, interest) are no longer in the count of groups the
page offers; whether each is gone from the proposals is for the owner to see on the shown
page, since the groups' names are sealed on the masked GET. Whether raising CONFIDENCE's population or lowering it changes that is
for the owner to try on the settings form once it lands (0.4.384 or after); the page's counts
line will say how many rules are applied and how many offered. The rung's other measurement -
rows a later identifier confirms or refutes - is not yet built.

0.4.382's rise (867 to 972 names, Recurring-stopped 31 to 38) was a false premise, not a fault in
the ladder: Starling's counterparty uid is per merchant LOCATION for card payments. The owner
decided (2026-10-08) that it stays an identity and the locations are gathered into the company.
Measured on the faithful large invented store, rebuilt from raw, with the corpus stating one uid
per merchant against three per merchant (a uid per branch, `tests/large_store_corpus.py`): names
51 (13 account, 25 source id, 2 stated, 11 description) -> 127 (13, 75, 27, 12); proposals 3 -> 28,
of which evidence (`SAME_ROWS`) groups 0 -> 25, each the three branches of one retailer; series 14
(3 stopped, 3 habit) -> 14 (3, 3), unchanged because the branch uids rotate within a payee the
corpus pays at irregular intervals. The constructed world in
`tests/analysis/test_entities_merchant_locations.py` is the case where it matters: twelve weekly
payments over three uids are no series before the merge and one weekly series of twelve after.
Prediction for the real store: the groups on the page include the multi-branch retailers; once the
owner merges one, its series join. Not measured on the real store; the habit's absence is not
explained by this and is not claimed to be.

The learned-rule rung (`LEARNED_RULE`, `analysis/learned_rules.py`, entities.md section 4a) takes
its two settings from the store with these defaults: SUPPORT 2 (one row is a description and
teaches no pattern) and CONFIDENCE 300 (with none of N other identified rows matching, the 95%
bound on the share that would is about 3/N, so 300 is "fewer than 1 in 100"; the strictest
reading a household's few thousand rows can still meet). Both are guesses until the real store is
read. Measured on the faithful large invented store, rebuilt from raw, at confidence off / 300 /
30: the rung found NO rule and linked no row (names 127, series 14, stopped 3, habit 3 each time),
because eight openings are shared by two or more parties and teach nothing - the corpus's
merchants each have three branch uids opening alike, which is the case the rule is built to
refuse. So the rung is proved on constructed worlds only
(`tests/analysis/test_entities_learned_rule.py`) and the large store neither confirms nor
refutes it; the real store is the first place it can show.

The predicted row above is a prediction and not a result, written before any real store was read,
in the words of the build that makes it (invented stores, counts only: the faithful large store
went from 40 names to 51, 3 proposals, 14 series, 6 stopped, with the same proposals, series, and
stopped as before the build; the three synthetic worlds from 9 names to 10, 0 proposals, 3 series,
0 stopped, 1 transfer series; measured again on the merged tree with the same figures):
- Starling transfers to a person collapse their spellings and references into one name each, and
  names fall where one person was paid under several spellings; people sharing a stated name are
  separated by account, so names rise there. The net on a store of mostly card spending is small.
- Card merchants are named by the bank's id for the party. If the bank's counterparty id is the
  merchant's (the premise of the corpus), the merchant count is unchanged and the labels are the
  stated names; if it is per branch, one brand becomes several names with one label, which the
  page would show as duplicates. This is the main unproven assumption, and the first look at the
  real store should count distinct ids per stated name.
- Statement-only months (descriptions with no stated party) join a party only where a row seen by
  both carries the same description-shape, or the description equals the stated name. The
  Nationwide months, whose reader now states the party, will be named by it and join a feed party
  by the stated-name join where the feed also states an id for that name.
- Rows from before any feed (export-only) keep their stated names and join nothing unless the same
  name was stated with an id later.
- The numbers to read off the real store, by kind: names by account, by source id, by stated name,
  by matched or truncated name, by description; series; stopped (a rise past 36 is the 0.4.361
  signature: a party split into a stopped half and a new half); and the habit (1 before, 0 when a
  party's months split).

What the rows say: the four-slot rule removed sixteen fragments, thirteen of them stopped
(0.4.357); keying the shape on a source-dependent field split one payee by source and cost the
habit (0.4.361, undone in 0.4.362); the account-first split finds one more payment, one more
income, and one more changed window than before (0.4.365, the same effect as the 12 -> 18 on
the large invented store); and the method-word, token, one-word-opening, and bank-name rules
cover 830 of 1,297 names in proposals against 529 of 1,335 before, with no group too broad.
0.4.366's row is the same lesson as 0.4.361's at a smaller scale: keeping the letters of a
word fused to a number changed the KEY rows are grouped by, so a payee printed with a
reference on some rows ("REF0042" -> "ref") and not on others took two names, and seven series
appeared, five of them stopped halves. A change made for comparison must not move the
identity; the fused-letters rule moves to the comparison tokens. The six too-broad groups are
the one-rule groups meeting the "fifty commonest tokens" floor: on a real store the commonest
tokens are the brands with the most variants, so a retailer's twenty towns were refused as
too broad - a word is common by appearing after many different opening words, not by count.
0.4.369's row answers the tiers question - 90% of the store's names come from a stated party -
and shows the learned link too thin to do the join alone: 34 rows linked, because a link needs
a description-only row whose shape exactly equals a both-fields row's shape, and a statement's
narrative rarely reduces to a feed's description. A party's feed months and statement months
stayed two names; the habit went to none and stopped rose by five (0.4.361's signature). The
rung added in 0.4.370: a description-only row whose description, compared as names are
compared, equals a stated party's name exactly is that party, said so; exact only, never a
prefix, ambiguity links to neither. 0.4.371's row answered that prediction: the exact rung
named 17 transactions and the habit and stopped lines did not move, so most description-only
rows print the party in some other form - a statement column's fixed-width truncation being
the likeliest - and 0.4.373 adds the truncation rung (an opening of exactly one stated party's
form, at least two words or eight letters, three or more letters of the cut word). If that
does not bring the habit back, the party is printed in a form neither exact nor a truncation,
and the owner's confirmation is the only honest next step.
The Entities page serves in 0.9 s masked at this size (0.65 s before the drill-down folds).
The owner's read of 0.4.367 (2026-10-07, with screenshots of a dozen groups, each with a true
reason and its rule tick): "Seems to be substantially better. The remaining oddities/mismatches
seem like they would be unfair to expect to be automated further." The residue he showed was
one retailer's possessive printed two ways and a wallet prefix (both rules, 0.4.368) and the
rest hand work by nature. So the text rules stop here; the next lift is R2c (the counterparty
as the identifier, with the learned alias) and the owner's merges, not more rules. The
too-broad groups were counted and shown nowhere; 0.4.368 lists them.
The owner's first read of the 0.4.365 proposals (2026-10-07): "There are some good matches
there but it's not good enough to blindly follow it." So: proposals stay one press per group
with the names shown and the transactions one fold away, there is no merge-everything press,
and the nudge gate (fewer than one wrong in ten) is not yet met by the rules alone; the
count of wrong groups among the first twenty, and of what kind, is still to be taken.

R2c, measured on the invented stores before the real one (counts; 0.4.367 against the build that
names a row by `name_of`, `learned_links` joining the rows a source states no counterparty for):

| Store | Names | Proposals (names covered) | Too broad | Series (stopped) |
|---|---|---|---|---|
| Large (6,617 rows, 453 with a counterparty) | 79 -> 68 (9 from the merchant name) | 29 (71) -> 27 (60) | none -> none | 18 (7) -> 18 (7) |
| Three synthetic worlds, seeds 1-3 (206 rows, 147 with a counterparty, each) | 25/24/25 -> 21 (9 from the merchant name) | 5 (16/15/16) -> 3 (10) | none -> none | 5 (2) -> 5 (2) |

The series and stopped counts do not move, which is what 0.4.361 failed (stopped 31 -> 36 on the
real store). No row on these stores is named through a link: the constructed cases in
`tests/pages/test_entities_rules.py` and `tests/analysis/test_entities_links.py` are the proof of
the join, and the real store is the first place it will show. Prediction for it: habit 1, stopped
about 31, series about 63, names well under 1,297.

## Which date a rhythm is measured on

The owner, 2026-10-07: "The transaction vs posted vs other dates may be relevant to determining
the periodicity of transactions, as part of determining which ones are recurring or habits."
They are, and today the detector reads one field (`value_date`) that means different things by
source: the card statement reader puts the TRANSACTION date there and keeps the entered date as
`posted`; Starling puts `transactionTime` there; TrueLayer puts its `timestamp`, which on a
real row was the POSTED date (feed 04-20 against the statement's transaction date 04-19). So a
weekly habit on a feed-fed card is fitted on posting days (Mondays and Tuesdays for Sunday
payments) and on a statement-fed month on the Sundays themselves, and the habit is the series
with the least slack - the first to vanish in each of today's regressions.

The rule to build: the derived row carries both dates consistently - the transaction date
where a source states one (check TrueLayer's `meta` for a separate transaction time, as it
carries a merchant name), else the posted date, marked as such - and the detector fits per
kind: a habit's and a scheduled payment's rhythm on the transaction date (when the owner
acted), a pulled payment's day on the posting date (when the collector took it, which is what
"due on the 27th" means), the tolerance absorbing the drift, and the series saying which date
it fitted on. Constructed test: a Sunday habit whose rows post on Mondays and Tuesdays is
still "most Sundays".

BUILT (the date meanings, then the per-kind fit). `value_date` is the transaction date and
`booking_date` the day the bank posted, entered, or settled it, where a source states both
(Starling: `transactionTime` and `settlementTime`; card statements: the row's date and its
entered date). TrueLayer states one date, `timestamp`, which its notes call the posting date,
and no separate transaction time, so both fields carry it and `Transaction.states_transaction_date`
is false for it. The detector fits a pulled series on `booking_date` and a habit or scheduled
series on `value_date`, falling back to the other where the preferred date keeps no cadence, and
`Series.dated_on` says which. Not solved: a habit seen only through the aggregator has only
posting days, so a Sunday habit it posts on Mondays and Tuesdays splits the weekday share and is
not found; and the fold keeps the latest sighting's `value_date`, so a row seen by both an
aggregator and a statement may carry either's meaning.

## Rejected so far

- **Moving TrueLayer's `value_date` to a transaction time**: there is none to move to, and
  `value_date` feeds the content key, so changing any source's `value_date` would change row
  identities. Only `booking_date` (not in the key) was changed, for Starling and statements.

- **The withdrawn "bank names" proposal rule** (0.4.364, withdrawn with R2c): offered two names
  as a merge to tick because their rows state one merchant. Rows that state one merchant are one
  name once the counterparty is the identifier, so the question it asked has no remaining content.

- **Grouping by account and payee** (the first version): refused when the owner said a
  subscription paid from another account one month is not missed. It also found more on the
  invented store, which is the cost of the replacement.
- **Fixed per-cadence tolerances in days for monthly** (30 plus or minus a few): month lengths
  and weekend shifts move the day; the usual day of the month with a tolerance does not drift.
- **A statistical model of gaps** (mean and variance): cannot tell a missed month from a rhythm
  change with three occurrences, and its verdicts are harder for a person to check than "the
  27th, within four days".
- **Joining payees by shared words**: a dental practice and an energy supplier share a trading
  name; they must stay apart.

## Learned rules as built (entities.md section 4a)

The rung is `analysis/learned_rules.py` (learning, state, sentences, the settings) read by
`entities.learned_links`; the steps below were cut in order, one commit each.

1. PAGE. `/entities` lists the rules (`entities.rule_views`, `EntitiesView.rules`), with the counts
   line (`summary_sentence`), a settings form posting to `/entities-rule-settings` (shown only on
   the unmasked page), and per rule its sentence, applied or offered state, and for an offered rule
   a Tick (`/entities-rule-tick`, `keep_rule`) and the descriptions it would link under a closed
   fold. Not this is the existing `/entity-link-refuse` on the entity page; the end-to-end
   withdrawal is `tests/cli/test_entities_learned_rules_page.py`. One preference select was added
   to the Entity, Entities, and Recurring page budgets earlier; this step adds none.
   Rejected: a floor that hides a weak rule (the owner's decision: show it, unticked).
2. KEEP. Keep (`/entity-link-keep`) on an inferred learned line calls `_keep_learned_rule`: the
   opening (`Alias.opening`) becomes a `begins` rule of the entity through the existing rule
   storage, and its provenance (rows that taught it, the day) is a preference
   `learned-rules.origin:<rule id>` read by the same one select as the settings (no page budget
   moves). The entity page lists the rule with "learned from N identified rows, kept by you on
   <day>"; the line shows "kept as a rule of this entity" and offers no presses. Rejected: storing
   the shape as a description identifier, as Keep does for an alias (it freezes one shape, not the
   claim). Not proven: a kept rule's later behaviour when the rule it came from is withdrawn; it
   stays, being the owner's.
3. RECURRING BASIS. `Series.inferred` counts the payments named by `LEARNED_RULE`
   (`_Leg.inferred`); the Recurring line adds ", 8 payments, 4 of them inferred from the
   description" only when it is non-zero. Found while testing: two sources' rows of the same
   amount a week apart are folded into one payment by the matcher, so the constructed world uses a
   penny's difference; a real statement and feed with equal amounts a week apart would fold too,
   which the rule never sees.
5. SPLIT INTO LOCATIONS (cut before 4). `/entity-split-locations` (`SPLIT_LOCATIONS`,
   `_split_into_locations`) makes a child per source id through the existing `make_child_entity`,
   named "<company> location N" by usage because nothing a source states tells locations apart;
   the commonest stays with the company when it holds no other kind of identifier (an entity with
   no name is removed). Not built: naming a location from its town; a series test of the split
   (no constructed world was found where the split changes a series, which merging, not splitting,
   is for).
4. DATA CONFIRMATION (schema 34, on top of 33's account identifiers). `inferred_links`
   (entity id, party, opening, decided, outcome) is written by `rule_confirmation.confirm_inferred`
   after rows land (the command line's `landing_finishers` wraps `settle`; the `verify` finishers
   cannot reach `analysis`), never on a GET. A pending record whose row has since an identifier OF
   THE SAME KIND (a source's id against a source's id, an account against an account) is AGREED
   when it names the recorded party and DISAGREED when it names another; a different kind settles
   nothing. The tallies are preferences beside the settings (`learned-rules.agreed:<key>` and
   `.disagreed:<key>`), so the pages read them in the same single select; one disagreement
   withdraws the rule. Measured while testing: the folded row takes the FEED's description, so a
   disagreeing row usually no longer opens as the rule does and the tally, not a shared opening,
   is what withdraws it. Not built: the withdrawal is shown on the Entities page only, not on the
   entity page; an identifier of another kind is left pending for ever; and the live count stays
   zero until a second source overlaps a row the rule named.
6. AT A GLANCE (after the owner read 0.4.386 on a phone: 118 rules listed, every one "linking 0
   rows" with the same five-line sentence). `method_sentence` is said once at the section head;
   `_rule_item` is one line with a closed drill-down; rules that link no row (and are not
   withdrawn) are one closed fold of one line each (`tests/pages/test_entities_learned_rules_
   layout.py` holds that 120 such rules add nothing outside the fold). Count defect: the head
   summed `NameOrigin.identified` (every row not inferred, including description-named ones)
   against a rule's `total - party rows` over rows with an identifier; they are now both
   identifier-carrying rows, and the rule's test population is those WITH a description, said in
   the method line. Not measured on the real store.
7. CHANNEL PHRASES. `www`, `visa purchase`, `zettle`, `sumup`, `paypal` (brand kept),
   `direct debit first payment`, and `interest` are `payment_methods.METHODS`; `google` is an
   `IGNORED_TRAILING` code. Measured while testing (a prediction I got wrong): a row's NAME is
   still its whole shape ("zettle alder"); the channel is set aside only in the comparison that
   proposes groups, so the tests assert `core_words`, not `name_of`. A group needs three shapes to
   be offered, so the control ("vendorpay") has three. `interest` was not in the owner's list of
   additions but was in his list of groups seen, and the two prints reduced to one word. On the
   large invented store before and after: names 127, proposals 28, series 14, unchanged, since it
   holds none of these phrases. Not red-checked against the old methods for each phrase.
8. LOCATION LABELS. `display_names` tells source ids that state one name apart (`_told_apart`):
   the words EVERY description of an id has and its group-mates do not, less the name, methods,
   and trailing codes ("branchco - york"), else "branchco (location N)" by usage then id. Store
   numbers cannot appear: a shape drops any word holding a digit. Accounts are left alone. Split
   into locations names children by the same label. Not done: a label that reads alike for
   two ids because both have the same extra words falls back to numbers, not to a longer part.

## Payments to held accounts as built (entities.md section 3a, schema 33)

The owner, 2026-10-08, on his phone: payments listed as "to accounts not held here" were often
accounts obdi already holds, with only a text box to name them, and no way to look at the payments.

- **"It is this account".** A select of the declared held accounts beside each unheld line and a
  press (`/entities-held`) that adds the line's number to that account. An account known only from
  its rows has no declaration to carry a number, so it is not offered and the store refuses it
  ("declare it first"); creating a bare declaration was rejected because the kind it would need
  (`known_accounts` works it out from the provider) is not known on the Entities page, and a wrong
  kind changes how the balance is derived.
- **An account carries many numbers** (`account_identifiers`, schema 33; 32 belongs to a change
  landing beside it). Rejected: widening `declared_accounts.identifier` to the held case, since a
  sort-code migration or a merger gives one balance history a second number, and one column holds
  one. An `account` number belongs to one account (a partial unique index) and a second press for
  the same account ADDS; the same number on another account is refused naming the first. External
  accounts keep the column, which `declare_account` also copies into the table;
  `_migrate_account_identifiers` copies the existing ones.
- **`first_seen`/`last_seen` are not stored.** The brief asked for the columns; they are read from
  the transactions (`Store.identifier_sightings`, one statement) when the edit page is drawn, since
  a stored copy would be a second truth that the next rebuild leaves stale.
- **Cards.** `kind = 'card'` keeps the last four digits of a card and refuses anything else; it
  joins no row (`declared_identifiers` reads `account` only), because a card's last four is shared
  by chance and a payment states a card as a card. The owner's `valid_from`/`valid_to` are kept
  beside, and cards on one account list in date order.
- **The fold.** Each unheld line has a closed fold of its newest ten payments (day and source
  masked; account, description as printed, and amount only when values are shown, each a ledger
  link) and "and N more", from the rows the page has already read: no statement per account.
- **A transfer whose other leg is not held says why** (`other_leg_notes`): an unpaired payment
  named for a held account whose first row (`overview.first_row_dates`) is later than the payment
  reads "<account>'s rows begin <day>, so the other leg is not held". No leg is created. Only the
  START of an account's rows is read; an account whose rows END before a payment is not noted.
- **Budgets.** The Entities page gained two statements (the held accounts, the first rows) and
  the entity page one; the bounds in `test_entities_speed` and `test_entity_page_speed` say so.
- **Not built / unproven.** The ledger does not name a transfer's other side by entity (it reads
  confirmed pairs only), so "your <label>" is on the Entities, entity, and Recurring pages and not
  on the ledger. Identifiers learned only from a confirmed pair are not listed on the edit page as
  "seen". The edit page prints last four digits only, never the whole number, shown or masked.
  The note is displayed on covered rows, which the Entities page reaches only for a name gathered
  into an entity. Nothing has been run against the real store.
