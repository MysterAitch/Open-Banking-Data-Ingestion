/**
 * Envelope handling, pure and separately testable.
 *
 * Three shapes arrive. The legacy one is the original flat payload:
 * { actualAccountId: [transactions] }. Version 2 wraps it and adds
 * provisioning: { version: 2, provision: [{canonical_id, label}],
 * accounts: {actualAccountId: [transactions]} }. Version 3 adds the
 * confirmed transfer pairs to link once the rows are in:
 * { version: 3, ..., transfers: [{debit: leg, credit: leg}] } where a leg is
 * { account, imported_id, date, amount }. Version 3 also names each account's
 * opening-balance row, which the import cannot keep exact on its own:
 * { opening_balances: [{ account, imported_id, date, amount }] }.
 * Beside the push, `kind` may name an audit, a prune, an align, or an empty; an
 * empty carries only `empty_accounts`, the rows the person was shown per account.
 * An align carries a push's request and an audit's, and the `confirmed` ceilings
 * and `scope` of its removal step (align.mjs).
 *
 * A declared version this file does not know is refused, never read as the
 * legacy shape: that fallthrough would treat "version", "provision" and
 * "accounts" as three Actual account ids.
 *
 * Provisioning exists so account creation is automated rather than
 * point-and-click: each provision entry becomes an Actual account, and the
 * minted binding flows back to the Python side, which merges it into the
 * account map before building the next envelope - so a provisioned
 * account's transactions ride the following push, not this one.
 */

const isLeg = (leg) =>
  leg &&
  typeof leg === 'object' &&
  typeof leg.account === 'string' &&
  leg.account &&
  typeof leg.imported_id === 'string' &&
  leg.imported_id &&
  Number.isInteger(leg.amount);

function parseTransfers(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((pair) => pair && isLeg(pair.debit) && isLeg(pair.credit))
    .map((pair) => ({ debit: pair.debit, credit: pair.credit }));
}

const isOpening = (entry) =>
  entry &&
  typeof entry === 'object' &&
  typeof entry.account === 'string' &&
  entry.account &&
  typeof entry.imported_id === 'string' &&
  entry.imported_id &&
  typeof entry.date === 'string' &&
  Number.isInteger(entry.amount);

function parseOpenings(raw) {
  if (!Array.isArray(raw)) return [];
  return raw.filter(isOpening).map((entry) => ({
    account: entry.account,
    imported_id: entry.imported_id,
    date: entry.date,
    amount: entry.amount,
  }));
}

// The counts a person confirmed before a prune: Actual account id -> whole
// number of rows shown. Absent means none; anything else malformed is refused
// because reading a damaged ceiling as "no ceiling" would delete more than
// the person agreed to.
function parseConfirmedCounts(raw, key) {
  if (raw === undefined) return {};
  const isMap = raw !== null && typeof raw === 'object' && !Array.isArray(raw);
  if (!isMap || !Object.values(raw).every((n) => Number.isInteger(n))) {
    throw new Error(
      `prune request: "${key}" must be an object of account id to whole number, ` +
        `got ${JSON.stringify(raw)}`,
    );
  }
  return { ...raw };
}

// Which accounts an align's removal may touch: Actual account id -> 'all' or
// 'explained'. Required, because a request that said nothing would otherwise be
// read as permission to prune every account.
function parseScope(raw) {
  const isMap = raw !== null && typeof raw === 'object' && !Array.isArray(raw);
  if (!isMap || !Object.values(raw).every((v) => v === 'all' || v === 'explained')) {
    throw new Error(
      'align request: "scope" must be an object of account id to "all" or "explained", ' +
        `got ${JSON.stringify(raw)}`,
    );
  }
  return { ...raw };
}

// What a person was shown before an empty: Actual account id -> rows. Unlike a
// prune's optional ceilings it is REQUIRED and may not be negative: an empty
// request that told nothing would read as "no ceiling" to a careless reader,
// and the applier reads it as "every account is unknown", which refuses.
function parseEmptyAccounts(raw) {
  const isMap = raw !== null && typeof raw === 'object' && !Array.isArray(raw);
  if (!isMap || !Object.values(raw).every((n) => Number.isInteger(n) && n >= 0)) {
    throw new Error(
      'empty request: "empty_accounts" must be an object of account id to ' +
        `non-negative whole number, got ${JSON.stringify(raw)}`,
    );
  }
  return { ...raw };
}

const KINDS = new Set(['push', 'audit', 'prune', 'empty', 'marker', 'align', 'categories']);

/** The envelope version a request to send categories carries. */
export const CATEGORIES_VERSION = 4;

/** Actual account id -> what obdi says its rows were for. A row that is malformed is refused with
 * the request: one dropped here would read as a row obdi names no category for, and be cleared. */
function parseCategories(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('categories must map an account to a list of rows');
  }
  for (const [account, rows] of Object.entries(raw)) {
    const sound =
      Array.isArray(rows) &&
      rows.every(
        (row) =>
          row &&
          typeof row.imported_id === 'string' &&
          row.imported_id &&
          (typeof row.category === 'string') !== Array.isArray(row.parts),
      );
    if (!sound) throw new Error(`categories for ${account} hold a row that cannot be read`);
  }
  return raw;
}

/** How many rows may change, or null for a request that only counts. */
function parseCeiling(raw) {
  if (raw === null || raw === undefined) return null;
  if (!Number.isInteger(raw) || raw < 0) {
    throw new Error(`confirmed must be a count or absent, not ${JSON.stringify(raw)}`);
  }
  return raw;
}

export function parseEnvelope(payload) {
  const declared =
    payload && typeof payload === 'object' && !Array.isArray(payload)
      ? payload.version
      : undefined;
  if (declared !== undefined && ![2, 3, CATEGORIES_VERSION].includes(declared)) {
    throw new Error(
      `unsupported envelope version ${JSON.stringify(declared)} ` +
        `(this applier reads 2, 3, and ${CATEGORIES_VERSION}) - applier and store are out of step`,
    );
  }
  if (declared !== undefined && payload.kind !== undefined && !KINDS.has(payload.kind)) {
    throw new Error(
      `unknown request kind ${JSON.stringify(payload.kind)} - applier and store are out of step`,
    );
  }
  // A version of its own, because an applier from before unknown kinds were refused reads one as
  // a push: it refuses the version instead.
  if ((declared === CATEGORIES_VERSION) !== (payload?.kind === 'categories')) {
    throw new Error(`categories are sent under envelope version ${CATEGORIES_VERSION} alone`);
  }
  if (declared === CATEGORIES_VERSION) {
    return {
      kind: 'categories',
      categories: parseCategories(payload.categories),
      confirmed: parseCeiling(payload.confirmed),
    };
  }
  if (declared === 2 || declared === 3) {
    const provision = Array.isArray(payload.provision) ? payload.provision : [];
    const accounts =
      payload.accounts && typeof payload.accounts === 'object'
        ? payload.accounts
        : {};
    const kind =
      payload.kind === 'audit' ||
      payload.kind === 'prune' ||
      payload.kind === 'empty' ||
      payload.kind === 'marker' ||
      payload.kind === 'align'
        ? payload.kind
        : 'push';
    return {
      // 'audit' asks for a read-back-and-compare instead of an import;
      // 'marker' asks only for the sync marker to be written and carries
      // nothing else the applier reads; anything else is a push.
      kind,
      // Only a prune has counts to confirm; on any other kind they are not
      // even read, so a stray key cannot widen what a push or audit does.
      ...(kind === 'prune'
        ? {
            clear_empty: parseConfirmedCounts(payload.clear_empty, 'clear_empty'),
            confirmed: parseConfirmedCounts(payload.confirmed, 'confirmed'),
          }
        : {}),
      ...(kind === 'empty' ? { empty_accounts: parseEmptyAccounts(payload.empty_accounts) } : {}),
      // Only an audit explains orphans, by the imported ids of rows obdi holds
      // as history. Anything that is not a string is dropped: a damaged list
      // can then only explain less, which makes the removal's guard stricter.
      ...(kind === 'audit' || kind === 'align'
        ? {
            history: Array.isArray(payload.history)
              ? payload.history.filter((id) => typeof id === 'string' && id)
              : [],
          }
        : {}),
      // An align's removal step is bounded by the same ceilings a prune is, and
      // by a scope: which accounts it may touch and whether it may take rows obdi
      // cannot explain. A malformed scope is refused, never read as "everywhere".
      ...(kind === 'align'
        ? {
            confirmed: parseConfirmedCounts(payload.confirmed, 'confirmed'),
            scope: parseScope(payload.scope),
          }
        : {}),
      provision: provision.filter(
        (entry) => entry && typeof entry.canonical_id === 'string' && entry.canonical_id,
      ),
      accounts,
      transfers: declared === 3 ? parseTransfers(payload.transfers) : [],
      openings: declared === 3 ? parseOpenings(payload.opening_balances) : [],
    };
  }
  // Legacy: the whole payload IS the accounts map.
  return {
    kind: 'push',
    provision: [],
    accounts: payload && typeof payload === 'object' ? payload : {},
    transfers: [],
    openings: [],
  };
}

export function mergeBindings(existing, minted) {
  // Dedupe by canonical id; the newest mint wins. Order is stable so the
  // pending-bindings file diffs cleanly between runs.
  const byCanonical = new Map();
  for (const entry of [...(existing ?? []), ...(minted ?? [])]) {
    if (entry && typeof entry.canonical_id === 'string' && entry.canonical_id) {
      byCanonical.set(entry.canonical_id, entry);
    }
  }
  return [...byCanonical.values()].sort((a, b) =>
    a.canonical_id.localeCompare(b.canonical_id),
  );
}

export function byQueuedStamp(a, b) {
  // Queue order is TEMPORAL, not alphabetical: every request filename
  // embeds its queued-at stamp after the kind prefix, and sorting whole
  // names made audit- precede push- within a tick regardless of when
  // each was pressed - the third member of the filename-versus-time bug
  // family in one day. Compare the stamps; the prefixes stay out of it.
  const stampOf = (name) => name.slice(name.indexOf('-') + 1);
  return stampOf(a) < stampOf(b) ? -1 : stampOf(a) > stampOf(b) ? 1 : 0;
}
