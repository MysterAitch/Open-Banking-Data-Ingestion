/**
 * Categories and splits sent to Actual, against the REAL budget engine (offline, one temporary
 * budget per test; nothing here touches a network).
 *
 * KNOWN ANSWERS, fixed before the first run. MAIN holds nine rows of -3000 and POT one of +3000:
 *
 *   1 no category, obdi says Food                      -> changed to Food
 *   2 Food already, obdi says food (another case)      -> already right, not written
 *   3 Food, obdi says Home                             -> changed to Home
 *   4 a category of the person's own group, obdi: Food -> changed, counted as replacing theirs
 *   5 no category, obdi says 1000 Food + 2000 Home     -> becomes a split; balance unmoved
 *   6 a leg of a transfer to POT, obdi says Food       -> left: transfer; still linked
 *   7 Food in obdi's group, obdi says nothing          -> cleared
 *   8 a category of the person's own, obdi nothing     -> left alone, not counted
 *   9 parts that come to 2999                          -> refused, untouched
 *  99 not in Actual                                    -> missing
 *
 * so five would change (1, 3, 4, 5, 7), one of them replacing the person's own. MAIN's balance is
 * -27000 before and after.
 */

import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';

import * as api from '@actual-app/api';

import { CATEGORY_GROUP, sendCategories } from './categories.mjs';

const idOf = (n) => `${String(n).padStart(64, '0')}:0`;
const settle = () => new Promise((resolve) => setTimeout(resolve, 300));
let budgets = 0;

async function withWorld(work) {
  const dataDir = await mkdtemp(join(tmpdir(), 'obdi-categories-'));
  const log = console.log;
  console.log = () => {};
  try {
    await api.init({ dataDir });
    try {
      budgets += 1;
      await api.runImport(`categories-${budgets}`, async () => {});
      const main = await api.createAccount({ name: 'MAIN' }, 0);
      const pot = await api.createAccount({ name: 'POT' }, 0);
      const ours = await api.createCategoryGroup({ name: CATEGORY_GROUP });
      const food = await api.createCategory({ name: 'Food', group_id: ours });
      const theirs = await api.createCategoryGroup({ name: 'By hand' });
      const treats = await api.createCategory({ name: 'Treats', group_id: theirs });
      const held = { 2: food, 3: food, 4: treats, 7: food, 8: treats };
      await api.importTransactions(
        main,
        [1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => ({
          account: main,
          date: '2026-03-01',
          amount: -3000,
          imported_id: idOf(n),
          payee_name: `P${n}`,
          ...(held[n] ? { category: held[n] } : {}),
        })),
      );
      await settle();
      const toPot = (await api.getPayees()).find((payee) => payee.transfer_acct === pot).id;
      const rows = async (account = main) =>
        api.getTransactions(account, '2026-01-01', '2026-12-31');
      const leg = (await rows()).find((row) => row.imported_id === idOf(6));
      await api.updateTransaction(leg.id, { payee: toPot });
      await settle();
      return await work({ main, pot, rows, treats });
    } finally {
      await api.shutdown();
    }
  } finally {
    console.log = log;
    await rm(dataDir, { recursive: true, force: true });
  }
}

const wantedOf = (main) => ({
  [main]: [
    { imported_id: idOf(1), category: 'Food' },
    { imported_id: idOf(2), category: 'food' },
    { imported_id: idOf(3), category: 'Home' },
    { imported_id: idOf(4), category: 'Food' },
    {
      imported_id: idOf(5),
      parts: [
        { amount: -1000, category: 'Food', note: 'lunch' },
        { amount: -2000, category: 'Home', note: '' },
      ],
    },
    { imported_id: idOf(6), category: 'Food' },
    { imported_id: idOf(9), parts: [{ amount: -2999, category: 'Food', note: '' }] },
    { imported_id: idOf(99), category: 'Food' },
  ],
});

async function namesOf(rows) {
  const names = new Map((await api.getCategories()).map((c) => [c.id, c.name]));
  return new Map(
    rows
      .filter((row) => row.imported_id)
      .map((row) => [
        Number(row.imported_id.slice(0, 64)),
        row.is_parent
          ? row.subtransactions
              .map((part) => `${part.amount} ${names.get(part.category)}`)
              .sort()
              .join(' + ')
          : (names.get(row.category) ?? ''),
      ]),
  );
}

const EXPECTED = {
  would_change: 5,
  replacing_yours: 1,
  already_right: 1,
  transfer: 1,
  refused: 1,
  missing: 1,
};

test('Categories_WhenOnlyAsked_SaysWhatWouldChangeAndChangesNothing', async () => {
  await withWorld(async ({ main, rows }) => {
    const before = await namesOf(await rows());
    const result = await sendCategories(api, wantedOf(main), { confirmed: null });
    await settle();

    const { would_change, replacing_yours, already_right, transfer, refused, missing } =
      result.counts;
    assert.deepEqual(
      { would_change, replacing_yours, already_right, transfer, refused, missing },
      EXPECTED,
    );
    assert.equal(result.counts.changed, 0);
    assert.deepEqual(await namesOf(await rows()), before);
    assert.ok(!(await api.getCategories()).some((c) => c.name === 'Home'), 'no category was made');
  });
});

test('Categories_WhenConfirmed_ChangesThoseRowsAndMovesNoMoney', async () => {
  await withWorld(async ({ main, pot, rows }) => {
    const result = await sendCategories(api, wantedOf(main), { confirmed: 5 });
    await settle();

    assert.equal(result.counts.changed, 5);
    assert.equal(result.counts.failed, 0);
    const now = await namesOf(await rows());
    assert.equal(now.get(1), 'Food');
    assert.equal(now.get(2), 'Food');
    assert.equal(now.get(3), 'Home');
    assert.equal(now.get(4), 'Food');
    assert.equal(now.get(5), '-1000 Food + -2000 Home');
    assert.equal(now.get(7), '');
    assert.equal(now.get(8), 'Treats');
    assert.equal(now.get(9), '');
    const leg = (await rows()).find((row) => row.imported_id === idOf(6));
    assert.ok(leg.transfer_id, 'the transfer is still linked');
    assert.equal((await rows(pot)).length, 1);
    assert.equal(await api.getAccountBalance(main), -27000);
    assert.equal(await api.getAccountBalance(pot), 3000);
  });
});

test('Categories_WhenSentTwice_TheSecondChangesNothing', async () => {
  await withWorld(async ({ main }) => {
    await sendCategories(api, wantedOf(main), { confirmed: 5 });
    await settle();
    const again = await sendCategories(api, wantedOf(main), { confirmed: 5 });

    assert.equal(again.counts.would_change, 0);
    assert.equal(again.counts.already_right, 5);
  });
});

test('Categories_WhenMoreWouldChangeThanWasConfirmed_ChangesNothingAndSaysSo', async () => {
  await withWorld(async ({ main, rows }) => {
    const before = await namesOf(await rows());
    const result = await sendCategories(api, wantedOf(main), { confirmed: 4 });
    await settle();

    assert.match(result.stopped, /5 would change and 4 were confirmed/);
    assert.equal(result.counts.changed, 0);
    assert.deepEqual(await namesOf(await rows()), before);
  });
});

test('Categories_WhenASplitIsUndone_KeepsTheBalance', async () => {
  await withWorld(async ({ main, rows }) => {
    await sendCategories(api, wantedOf(main), { confirmed: 5 });
    await settle();
    const without = { [main]: wantedOf(main)[main].filter((w) => w.imported_id !== idOf(5)) };
    without[main].push({ imported_id: idOf(5), category: 'Home' });
    const undone = await sendCategories(api, without, { confirmed: 1 });
    await settle();

    assert.equal(undone.counts.changed, 1);
    assert.equal((await namesOf(await rows())).get(5), '-3000 Home');
    assert.equal(await api.getAccountBalance(main), -27000);
    const again = await sendCategories(api, without, { confirmed: 1 });
    assert.equal(again.counts.would_change, 0, 'one part of the whole reads as that category');
  });
});

test('Categories_WhenASplitIsRemovedAndNothingReplacesIt_KeepsTheBalance', async () => {
  await withWorld(async ({ main, rows }) => {
    await sendCategories(api, wantedOf(main), { confirmed: 5 });
    await settle();
    const without = { [main]: wantedOf(main)[main].filter((w) => w.imported_id !== idOf(5)) };
    const undone = await sendCategories(api, without, { confirmed: 1 });
    await settle();

    assert.equal(undone.counts.changed, 1);
    assert.equal((await namesOf(await rows())).get(5), '-3000 undefined');
    assert.equal(await api.getAccountBalance(main), -27000);
    const again = await sendCategories(api, without, { confirmed: 1 });
    assert.equal(again.counts.would_change, 0);
  });
});
