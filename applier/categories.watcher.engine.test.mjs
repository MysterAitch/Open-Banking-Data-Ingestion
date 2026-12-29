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

async function answerTo(confirmed) {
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
      for (const [invented, rows] of Object.entries(BUILT.categories)) {
        categories[ids[invented]] = rows;
        await api.importTransactions(ids[invented], [
          {
            account: ids[invented],
            date: '2026-07-05',
            amount: amounts[invented],
            imported_id: rows[0].imported_id,
            payee_name: 'Shop',
          },
        ]);
      }
      await settle();
      await mkdir(join(base, 'requests'), { recursive: true });
      await writeFile(
        join(base, 'requests', NAME),
        JSON.stringify({ ...BUILT, categories, confirmed }),
      );
      let refreshed = 0;
      const phases = new Set();
      const result = await processRequest(
        NAME,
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
      const names = new Map((await api.getCategories()).map((c) => [c.id, c.name]));
      const named = {};
      for (const [invented, id] of Object.entries(ids)) {
        const [row] = await api.getTransactions(id, '2026-01-01', '2026-12-31');
        named[invented] = {
          amount: row.amount,
          balance: await api.getAccountBalance(id),
          says: row.subtransactions?.length
            ? row.subtransactions.map((part) => `${names.get(part.category)} ${part.amount}`)
            : (names.get(row.category) ?? null),
        };
      }
      const markers = (await api.getAccounts()).filter((a) => a.name.endsWith(' obdi marker'));
      return { result, named, refreshed, markers: markers.length, phases: [...phases] };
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

test('Categories, when more would change than was confirmed, stops with nothing changed', async () => {
  const { result, named, refreshed, markers } = await answerTo(1);

  assert.ok(result.stopped);
  assert.equal(result.counts.changed, 0);
  assert.deepEqual(named, UNTOUCHED);
  assert.deepEqual([markers, refreshed], [0, 0]);
});
