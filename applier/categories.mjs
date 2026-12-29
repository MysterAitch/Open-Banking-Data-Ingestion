/**
 * What each payment was for, sent to Actual: obdi's categories and splits, set on rows that are
 * already there.
 *
 * Not part of a push, because an import fills an empty category and silently keeps a different
 * one, so a push could never correct any; and because a push runs with nobody watching. This is
 * asked for by a press, in two steps: with `confirmed` null it only counts what would change, and
 * with a number it changes the rows if no more than that many would.
 *
 * Obdi's categories live in one group, `CATEGORY_GROUP`. A row obdi names a category for takes it
 * whatever it held, and one that held the person's own is counted apart (`replacing_yours`). A
 * row obdi names none for is cleared only where what it holds is in obdi's group.
 *
 * REFUSED HERE, whatever the request says, because Actual does each without an error and each
 * changes money (measured on the pinned library, 26.10.0; the table is in
 * docs/design/2026-10-commitments/notes.md):
 * - parts that do not add up to their row: the account's balance then counts the parts;
 * - a split left with no parts: the balance loses the whole amount. A split obdi no longer has is
 *   made whole by `makeWhole` instead, since one left as a single part could never be linked as a
 *   transfer (`judgePair` in transfers.mjs);
 * - a leg of a transfer: parts break its link and make rows in the other account.
 */

import { isObdiImportedId, readAccountRows } from './audit.mjs';
import { makeYielder } from './turn.mjs';

export const CATEGORY_GROUP = 'obdi';

const keyOf = (name) => name.trim().toLowerCase();
const isName = (value) => typeof value === 'string' && value.trim() !== '';

/** What a request asks of a row, as parts: one of the whole amount where it is not split. Null
 * where it is malformed or does not add up. A note is compared only where obdi declared parts. */
function partsWanted(wanted, amount) {
  if (wanted.parts === undefined) {
    return isName(wanted.category) ? [{ amount, category: wanted.category, note: null }] : null;
  }
  if (!Array.isArray(wanted.parts) || !wanted.parts.length) return null;
  const sound = wanted.parts.every((p) => p && Number.isInteger(p.amount) && isName(p.category));
  if (!sound || wanted.parts.reduce((sum, p) => sum + p.amount, 0) !== amount) return null;
  return wanted.parts.map((p) => ({ ...p, note: p.note ?? '' }));
}

/** What a row holds now, in the same shape, with category ids. */
function partsHeld(row) {
  const parts = row.is_parent ? (row.subtransactions ?? []) : [row];
  return parts.map((p) => ({ amount: p.amount, category: p.category ?? null, note: p.notes ?? '' }));
}

function sameParts(held, wanted) {
  if (held.length !== wanted.length) return false;
  const left = [...held];
  return wanted.every((want) => {
    const at = left.findIndex(
      (have) =>
        have.amount === want.amount &&
        have.category === want.id &&
        (want.note === null || have.note === want.note),
    );
    if (at < 0) return false;
    left.splice(at, 1);
    return true;
  });
}

const isTransfer = (row) =>
  Boolean(row.transfer_id) || (row.subtransactions ?? []).some((part) => part.transfer_id);

/** Whether what is asked is the row as one whole, not declared as parts, and it is split now. */
const isToBeWhole = (row, parts) =>
  Boolean(row.is_parent) && parts.length === 1 && parts[0].note === null;

/** The row once `ready` holds of it, or an error naming what it was waiting for. */
async function rowOnce(client, { accountId, row, ready, settle, what }) {
  const deadline = Date.now() + settle.timeoutMs;
  for (;;) {
    const rows = await client.getTransactions(accountId, row.date, row.date);
    const now = rows.find((r) => r.id === row.id);
    if (now && now.amount === row.amount && ready(now)) return now;
    if (Date.now() >= deadline) throw new Error(`the row did not read back as ${what}`);
    await new Promise((resolve) => setTimeout(resolve, settle.intervalMs));
  }
}

/** Makes a split row one whole again: one part of the whole amount first, so the balance is right
 * at every step, and then that part is deleted, which leaves an ordinary row. */
async function makeWhole(client, { accountId, row, category, settle }) {
  await client.updateTransaction(row.id, { subtransactions: [{ amount: row.amount, category }] });
  const single = await rowOnce(client, {
    accountId,
    row,
    settle,
    ready: (r) => r.subtransactions?.length === 1 && r.subtransactions[0].amount === row.amount,
    what: 'one part',
  });
  await client.deleteTransaction(single.subtransactions[0].id);
  await rowOnce(client, { accountId, row, settle, ready: (r) => !r.is_parent, what: 'whole' });
  await client.updateTransaction(row.id, { category });
}

export async function sendCategories(client, accounts, options = {}) {
  const { confirmed = null, onProgress = () => {} } = options;
  const settle = options.settle ?? { timeoutMs: 10000, intervalMs: 100 };
  const counts = {
    would_change: 0,
    replacing_yours: 0,
    clearing: 0,
    already_right: 0,
    transfer: 0,
    refused: 0,
    missing: 0,
    ambiguous: 0,
    off_budget: 0,
    changed: 0,
    failed: 0,
  };
  const maybeYield = makeYielder();

  const groups = await client.getCategoryGroups();
  const group = groups.find((g) => keyOf(g.name) === CATEGORY_GROUP);
  const idByName = new Map((group?.categories ?? []).map((c) => [keyOf(c.name), c.id]));
  const ours = new Set(idByName.values());
  const known = new Map((await client.getAccounts()).map((account) => [account.id, account]));

  const changes = [];
  for (const [accountId, asked] of Object.entries(accounts)) {
    if (known.get(accountId)?.offbudget) {
      // An account outside the budget has no categories.
      counts.off_budget += asked.length;
      continue;
    }
    const byId = new Map();
    for (const row of known.has(accountId) ? await readAccountRows(client, accountId) : []) {
      if (row.is_child || !isObdiImportedId(row.imported_id)) continue;
      byId.set(row.imported_id, [...(byId.get(row.imported_id) ?? []), row]);
    }
    const named = new Set();
    for (const wanted of asked) {
      await maybeYield();
      named.add(wanted.imported_id);
      const found = byId.get(wanted.imported_id) ?? [];
      if (found.length !== 1) {
        counts[found.length ? 'ambiguous' : 'missing'] += 1;
        continue;
      }
      const [row] = found;
      if (isTransfer(row)) {
        counts.transfer += 1;
        continue;
      }
      const parts = partsWanted(wanted, row.amount);
      if (parts === null) {
        counts.refused += 1;
        continue;
      }
      const held = partsHeld(row);
      const resolved = parts.map((p) => ({ ...p, id: idByName.get(keyOf(p.category)) }));
      if (sameParts(held, resolved) && !isToBeWhole(row, parts)) {
        counts.already_right += 1;
        continue;
      }
      if (held.some((p) => p.category && !ours.has(p.category))) counts.replacing_yours += 1;
      changes.push({ accountId, row, parts });
    }
    for (const [importedId, found] of byId) {
      if (named.has(importedId) || found.length !== 1 || isTransfer(found[0])) continue;
      if (!partsHeld(found[0]).some((p) => ours.has(p.category))) continue;
      counts.clearing += 1;
      changes.push({
        accountId,
        row: found[0],
        parts: [{ amount: found[0].amount, category: null, note: null }],
      });
    }
  }
  counts.would_change = changes.length;
  if (confirmed === null || !changes.length) return { counts };
  if (changes.length > confirmed) {
    return {
      counts,
      stopped: `${changes.length} would change and ${confirmed} were confirmed; nothing was changed`,
    };
  }

  const groupId = group?.id ?? (await client.createCategoryGroup({ name: CATEGORY_GROUP }));
  for (const { parts } of changes) {
    for (const { category } of parts) {
      if (category === null || idByName.has(keyOf(category))) continue;
      const id = await client.createCategory({ name: category.trim(), group_id: groupId });
      idByName.set(keyOf(category), id);
    }
  }

  let done = 0;
  let waiting = [];
  for (const { accountId, row, parts } of changes) {
    await maybeYield();
    const resolved = parts.map((p) => ({
      ...p,
      id: p.category === null ? null : idByName.get(keyOf(p.category)),
    }));
    const single = resolved.length === 1 && !row.is_parent;
    const whole = isToBeWhole(row, parts);
    try {
      if (whole) {
        await makeWhole(client, { accountId, row, category: resolved[0].id, settle });
      } else {
        await client.updateTransaction(
          row.id,
          single
            ? { category: resolved[0].id }
            : {
                subtransactions: resolved.map((p) => ({
                  amount: p.amount,
                  category: p.id,
                  notes: p.note || null,
                })),
              },
        );
      }
      waiting.push({ accountId, id: row.id, amount: row.amount, resolved, whole });
    } catch {
      counts.failed += 1;
    }
    done += 1;
    onProgress({ done, total: changes.length });
  }

  // An update resolves before it can be read back (see `applyOpeningBalances` in lib.mjs), so a
  // row is counted as changed only once it reads as asked.
  const deadline = Date.now() + settle.timeoutMs;
  while (waiting.length) {
    const rows = new Map();
    for (const accountId of new Set(waiting.map((w) => w.accountId))) {
      for (const row of await readAccountRows(client, accountId)) rows.set(row.id, row);
    }
    const still = waiting.filter(({ id, amount, resolved, whole }) => {
      const row = rows.get(id);
      if (!row || row.amount !== amount || (whole && row.is_parent)) return true;
      return !sameParts(partsHeld(row), resolved);
    });
    counts.changed += waiting.length - still.length;
    waiting = still;
    if (!waiting.length || Date.now() >= deadline) break;
    await new Promise((resolve) => setTimeout(resolve, settle.intervalMs));
  }
  counts.failed += waiting.length;
  return { counts };
}
