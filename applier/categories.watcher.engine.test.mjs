/**
 * A categories request through the watcher's own dispatch and the REAL budget engine, offline.
 *
 * The request is `categories.request.json`, which obdi's own tests hold its builder to
 * (tests/cli/test_categories_actual.py), so the two languages are tested on one file. Only the
 * two invented account ids are replaced here with the ones the engine made.
 *
 * KNOWN ANSWERS, fixed before the first run. MAIN holds the -10000 row, POT the -120000 one:
 *   - asked with no ceiling   -> two would change, none did, no marker, no refresh
 *   - with a ceiling of two   -> Food on the first, House and Gifts on the second, both balances
 *                                unmoved, a marker written and the snapshot refreshed
 *   - with a ceiling of one   -> stopped, nothing changed, no marker, no refresh
 *
 * And what the unattended jobs do to that budget afterwards, since they run after every pull:
 *   - an audit                -> clean: one row present in each account, none missing, none of the
 *                                owner's own, both balances agreeing
 *   - a push of the same rows -> nothing added; the category and the split are as they were
 *   - a push that has since proved the split row one side of a transfer -> the pair is skipped and
 *                                said, no row is made; after a sending of categories, which clears
 *                                the split, the next push links it. No balance moves at any step
 */

import assert from 'node:assert/strict';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import process from 'node:process';
import { test } from 'node:test';

import * as api from '@actual-app/api';

const NOW = new Date('2026-10-02T20:41:09Z');
const NAME = 'categories-20261002T204109000000Z.json';
const BUILT = JSON.parse(
  await readFile(new URL('./categories.request.json', import.meta.url), 'utf8'),
);

const settle = () => new Promise((resolve) => setTimeout(resolve, 300));

// `followUp` is given `ask(kind, rest)`, which runs one more request over the same budget, and the
// two accounts' ids and rows as a push would send them.
async function answerTo(confirmed, followUp = async () => undefined) {
  const base = await mkdtemp(join(tmpdir(), 'obdi-categories-watch-'));
  const dataDir = await mkdtemp(join(tmpdir(), 'obdi-categories-budget-'));
  const previous = process.env.OBDI_ACTUAL_DIR;
  const log = console.log;
  process.env.OBDI_ACTUAL_DIR = base;
  console.log = () => {};
  try {
    // The request directory is read when the module loads.
    const { processRequest } = await import(`./watcher.mjs?categories-${Math.random()}`);
    await api.init({ dataDir });
    try {
      await api.runImport(`categories-watch-${Math.random()}`, async () => {});
      const ids = {
        'act-main': await api.createAccount({ name: 'MAIN' }, 0),
        'act-pot': await api.createAccount({ name: 'POT' }, 0),
      };
      const amounts = { 'act-main': -10000, 'act-pot': -120000 };
      const categories = {};
      const accounts = {};
      for (const [invented, rows] of Object.entries(BUILT.categories)) {
        categories[ids[invented]] = rows;
        accounts[ids[invented]] = [
          {
            date: '2026-07-05',
            amount: amounts[invented],
            imported_id: rows[0].imported_id,
            payee_name: 'Shop',
            cleared: true,
          },
        ];
        await api.importTransactions(ids[invented], accounts[ids[invented]]);
      }
      await settle();
      await mkdir(join(base, 'requests'), { recursive: true });
      let refreshed = 0;
      const phases = new Set();
      const run = async (name, payload) => {
        await writeFile(join(base, 'requests', name), JSON.stringify(payload));
        const answer = await processRequest(
          name,
          ({ phase }) => phases.add(phase),
          (work) =>
            work(api, {
              refreshSnapshot: async () => {
                refreshed += 1;
                return { refreshed: true };
              },
            }),
          () => NOW,
        );
        await settle();
        return answer;
      };
      const result = await run(NAME, { ...BUILT, categories, confirmed });
      const later = await followUp(
        (kind, rest) =>
          run(`${kind}-20261002T205000000000Z.json`, { version: 3, kind, transfers: [], ...rest }),
        { ids, accounts },
      );
      const names = new Map((await api.getCategories()).map((c) => [c.id, c.name]));
      const named = {};
      for (const [invented, id] of Object.entries(ids)) {
        const rows = await api.getTransactions(id, '2026-01-01', '2026-12-31');
        const row = rows.find((r) => r.imported_id === BUILT.categories[invented][0].imported_id);
        named[invented] = {
          amount: row.amount,
          balance: await api.getAccountBalance(id),
          says: row.subtransactions?.length
            ? row.subtransactions.map((part) => `${names.get(part.category)} ${part.amount}`)
            : (names.get(row.category) ?? null),
        };
      }
      const markers = (await api.getAccounts()).filter((a) => a.name.endsWith(' obdi marker'));
      return { result, later, named, refreshed, markers: markers.length, phases: [...phases] };
    } finally {
      await api.shutdown();
    }
  } finally {
    console.log = log;
    if (previous === undefined) delete process.env.OBDI_ACTUAL_DIR;
    else process.env.OBDI_ACTUAL_DIR = previous;
    await rm(base, { recursive: true, force: true });
    await rm(dataDir, { recursive: true, force: true });
  }
}

const UNTOUCHED = {
  'act-main': { amount: -10000, balance: -10000, says: null },
  'act-pot': { amount: -120000, balance: -120000, says: null },
};

test('Categories, when only asked for a count, says how many and changes nothing', async () => {
  const { result, named, refreshed, markers } = await answerTo(null);

  assert.equal(result.ok, true);
  assert.equal(result.kind, 'categories');
  assert.equal(result.only_counted, true);
  assert.equal(result.counts.would_change, 2);
  assert.equal(result.counts.changed, 0);
  assert.deepEqual(named, UNTOUCHED);
  assert.deepEqual([markers, refreshed], [0, 0]);
});

test('Categories, when the count is confirmed, sets them, marks the write, and refreshes', async () => {
  const { result, named, refreshed, markers, phases } = await answerTo(2);

  assert.equal(result.only_counted, false);
  assert.equal(result.counts.changed, 2);
  assert.equal(result.counts.failed, 0);
  assert.equal(named['act-main'].says, 'Food');
  assert.deepEqual([...named['act-pot'].says].sort(), ['Gifts -100', 'House -119900']);
  assert.deepEqual(
    [named['act-main'].balance, named['act-pot'].balance],
    [-10000, -120000],
  );
  assert.deepEqual([markers, refreshed], [1, 1]);
  assert.equal(result.snapshot.refreshed, true);
  assert.deepEqual(phases, ['categorising']);
});

const SENT_SPLIT = ['Gifts -100', 'House -119900'];

test('An audit after a category and a split were sent finds nothing different', async () => {
  const { later: audit } = await answerTo(2, (ask, { accounts }) => ask('audit', { accounts }));

  assert.equal(audit.ok, true);
  const bound = audit.accounts.filter((account) => !account.unbound_in_actual);
  assert.equal(bound.length, 2);
  for (const account of bound) {
    const { present, missing, human, orphaned, diverged, duplicated } = account;
    assert.deepEqual(
      { present, missing, human, orphaned, diverged, duplicated },
      { present: 1, missing: 0, human: 0, orphaned: 0, diverged: 0, duplicated: 0 },
      account.name,
    );
    assert.equal(account.balance.agrees, true, account.name);
  }
});

test('A push after a category and a split were sent leaves both as they were', async () => {
  const { later: push, named } = await answerTo(2, (ask, { accounts }) =>
    ask('push', { accounts, provision: [], opening_balances: [] }),
  );

  assert.equal(push.ok, true);
  assert.equal(push.added, 0);
  assert.equal(named['act-main'].says, 'Food');
  assert.deepEqual([...named['act-pot'].says].sort(), SENT_SPLIT);
  assert.deepEqual(
    [named['act-main'].balance, named['act-pot'].balance],
    [-10000, -120000],
  );
});

test('A sent split since proved a transfer is not linked until it is cleared, then is', async () => {
  const arriving = `${'c'.repeat(64)}:0`;
  const { later, named } = await answerTo(2, async (ask, { ids, accounts }) => {
    const main = ids['act-main'];
    const pot = ids['act-pot'];
    const pushed = {
      accounts: {
        ...accounts,
        [main]: [
          ...accounts[main],
          {
            date: '2026-07-05',
            amount: 120000,
            imported_id: arriving,
            payee_name: 'From POT',
            cleared: true,
          },
        ],
      },
      provision: [],
      opening_balances: [],
      transfers: [
        {
          debit: {
            account: pot,
            imported_id: BUILT.categories['act-pot'][0].imported_id,
            date: '2026-07-05',
            amount: -120000,
          },
          credit: { account: main, imported_id: arriving, date: '2026-07-05', amount: 120000 },
        },
      ],
    };
    const rowsHeld = async () => {
      const held = [];
      for (const id of [main, pot]) {
        held.push((await api.getTransactions(id, '2026-01-01', '2026-12-31')).length);
      }
      return held;
    };
    const first = await ask('push', pushed);
    const afterFirst = await rowsHeld();
    // obdi names no category for a payment it has proved a transfer.
    const cleared = await ask('categories', {
      version: 4,
      categories: { [main]: BUILT.categories['act-main'], [pot]: [] },
      confirmed: 1,
    });
    const second = await ask('push', pushed);
    return { first, afterFirst, cleared, second, afterSecond: await rowsHeld() };
  });

  assert.deepEqual(later.afterFirst, [2, 1]);
  assert.equal(later.first.transfers.linked, 0);
  assert.equal(later.first.transfers.failed, 0);
  assert.deepEqual(later.first.transfers.skipped, { split: 1 });
  assert.equal(later.cleared.counts.clearing, 1);
  assert.equal(later.cleared.counts.changed, 1);
  assert.equal(later.second.transfers.linked, 1);
  assert.deepEqual(later.afterSecond, [2, 1]);
  assert.deepEqual(
    [named['act-main'].balance, named['act-pot'].balance],
    [110000, -120000],
  );
});

test('Categories, when more would change than was confirmed, stops with nothing changed', async () => {
  const { result, named, refreshed, markers } = await answerTo(1);

  assert.ok(result.stopped);
  assert.equal(result.counts.changed, 0);
  assert.deepEqual(named, UNTOUCHED);
  assert.deepEqual([markers, refreshed], [0, 0]);
});
