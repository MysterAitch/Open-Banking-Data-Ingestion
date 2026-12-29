import assert from 'node:assert/strict';
import { test } from 'node:test';

import { mergeBindings, parseEnvelope } from './envelope.mjs';

test('a version-1 flat payload is entirely accounts, nothing to provision', () => {
  const parsed = parseEnvelope({ 'act-1': [{ imported_id: 'k:0' }] });
  assert.deepEqual(parsed.provision, []);
  assert.deepEqual(Object.keys(parsed.accounts), ['act-1']);
});

test('a version-2 envelope separates provisioning from transactions', () => {
  const parsed = parseEnvelope({
    version: 2,
    provision: [
      { canonical_id: 'halifax-reward', label: 'Reward (halifax)' },
      { not_valid: true },
    ],
    accounts: { 'act-1': [] },
  });
  assert.deepEqual(parsed.provision, [
    { canonical_id: 'halifax-reward', label: 'Reward (halifax)' },
  ]);
  assert.deepEqual(Object.keys(parsed.accounts), ['act-1']);
});

const LEG_A = { account: 'act-1', imported_id: 'k-a:0', date: '2026-09-02', amount: -150000 };
const LEG_B = { account: 'act-2', imported_id: 'k-b:0', date: '2026-09-02', amount: 150000 };

test('a version-3 envelope carries its transfer pairs alongside the accounts', () => {
  const parsed = parseEnvelope({
    version: 3,
    provision: [],
    accounts: { 'act-1': [], 'act-2': [] },
    transfers: [{ debit: LEG_A, credit: LEG_B }],
  });
  assert.deepEqual(parsed.transfers, [{ debit: LEG_A, credit: LEG_B }]);
  assert.deepEqual(Object.keys(parsed.accounts), ['act-1', 'act-2']);
  assert.equal(parsed.kind, 'push');
});

test('a version-3 envelope with no transfers array parses with none', () => {
  assert.deepEqual(parseEnvelope({ version: 3, accounts: {} }).transfers, []);
  assert.deepEqual(parseEnvelope({ version: 3, accounts: {}, transfers: 'nope' }).transfers, []);
});

test('malformed transfer entries are dropped and well-formed ones kept', () => {
  const parsed = parseEnvelope({
    version: 3,
    accounts: {},
    transfers: [
      { debit: LEG_A, credit: LEG_B },
      null,
      'text',
      { debit: LEG_A },
      { debit: LEG_A, credit: { ...LEG_B, imported_id: '' } },
      { debit: LEG_A, credit: { ...LEG_B, account: 7 } },
      { debit: LEG_A, credit: { ...LEG_B, amount: 1.5 } },
    ],
  });
  assert.equal(parsed.transfers.length, 1);
});

test('version 2 and the legacy flat shape still parse, with no transfers', () => {
  assert.deepEqual(parseEnvelope({ version: 2, accounts: { 'act-1': [] } }).transfers, []);
  const legacy = parseEnvelope({ 'act-1': [{ imported_id: 'k:0' }] });
  assert.deepEqual(legacy.transfers, []);
  assert.deepEqual(Object.keys(legacy.accounts), ['act-1']);
});

test('an unknown declared version is refused, never read as a map of accounts', () => {
  for (const version of [1, 5, 99, '3', null]) {
    assert.throws(
      () => parseEnvelope({ version, provision: [], accounts: {} }),
      /unsupported envelope version/,
      `version ${JSON.stringify(version)} must be refused`,
    );
  }
});

test('minted bindings merge with pending ones, newest winning per canonical', () => {
  const merged = mergeBindings(
    [{ canonical_id: 'a', actual_account_id: 'old' }],
    [
      { canonical_id: 'a', actual_account_id: 'new' },
      { canonical_id: 'b', actual_account_id: 'b-1' },
    ],
  );
  assert.deepEqual(merged, [
    { canonical_id: 'a', actual_account_id: 'new' },
    { canonical_id: 'b', actual_account_id: 'b-1' },
  ]);
});

test('an audit envelope is recognised; an unknown kind is refused, never read as a push', () => {
  assert.equal(parseEnvelope({ version: 2, kind: 'audit', accounts: {} }).kind, 'audit');
  assert.equal(parseEnvelope({ version: 2, accounts: {} }).kind, 'push');
  assert.throws(
    () => parseEnvelope({ version: 2, kind: 'surprise', accounts: {} }),
    /unknown request kind "surprise"/,
  );
  assert.equal(parseEnvelope({ 'act-1': [] }).kind, 'push');
});

test('categories are read under their own version alone', () => {
  const categories = { 'act-1': [{ imported_id: 'k:0', category: 'Food' }] };
  const kind = 'categories';
  assert.deepEqual(parseEnvelope({ version: 4, kind, categories }), {
    kind,
    categories,
    confirmed: null,
  });
  assert.equal(parseEnvelope({ version: 4, kind, categories, confirmed: 7 }).confirmed, 7);
  assert.throws(() => parseEnvelope({ version: 3, kind, categories }), /version 4 alone/);
  assert.throws(() => parseEnvelope({ version: 4, accounts: {} }), /version 4 alone/);
});

test('a categories request that cannot be read whole is refused, never read in part', () => {
  const read = (rows, confirmed) => () =>
    parseEnvelope({ version: 4, kind: 'categories', categories: rows, confirmed });
  assert.throws(read(undefined), /must map an account/);
  assert.throws(read({ a: 'x' }), /cannot be read/);
  assert.throws(read({ a: [{ category: 'Food' }] }), /cannot be read/);
  assert.throws(read({ a: [{ imported_id: 'k:0' }] }), /cannot be read/);
  assert.throws(read({ a: [] }, '5'), /must be a count/);
  assert.throws(read({ a: [] }, -1), /must be a count/);
});

test('the queue drains in the order things were pressed, not the alphabet', async () => {
  const { byQueuedStamp } = await import('./envelope.mjs');
  const names = [
    'audit-20260802T185240377472Z.json',
    'push-20260802T184956216920Z.json',
    'audit-20260802T185427538211Z.json',
  ];
  names.sort(byQueuedStamp);
  assert.deepEqual(names, [
    'push-20260802T184956216920Z.json',
    'audit-20260802T185240377472Z.json',
    'audit-20260802T185427538211Z.json',
  ]);
});

const OPENING_ENTRY = {
  account: 'act-1',
  imported_id: 'obdi-opening:halifax-current',
  date: '2026-08-31',
  amount: 100000,
};

test('a version-3 envelope names its opening-balance rows', () => {
  const parsed = parseEnvelope({
    version: 3,
    accounts: {},
    opening_balances: [OPENING_ENTRY],
  });
  assert.deepEqual(parsed.openings, [OPENING_ENTRY]);
});

test('an envelope with no opening_balances parses with none, whatever else it holds', () => {
  assert.deepEqual(parseEnvelope({ version: 3, accounts: {} }).openings, []);
  assert.deepEqual(
    parseEnvelope({ version: 3, accounts: {}, opening_balances: 'nope' }).openings,
    [],
  );
  assert.deepEqual(parseEnvelope({ version: 2, accounts: {} }).openings, []);
  assert.deepEqual(parseEnvelope({ 'act-1': [] }).openings, []);
});

test('malformed opening entries are dropped and well-formed ones kept', () => {
  const parsed = parseEnvelope({
    version: 3,
    accounts: {},
    opening_balances: [
      OPENING_ENTRY,
      null,
      'text',
      { ...OPENING_ENTRY, account: '' },
      { ...OPENING_ENTRY, imported_id: 7 },
      { ...OPENING_ENTRY, date: 20260831 },
      { ...OPENING_ENTRY, amount: 1.5 },
      { ...OPENING_ENTRY, amount: '100000' },
    ],
  });
  assert.deepEqual(parsed.openings, [OPENING_ENTRY]);
});

test('an audit or prune envelope carries its opening entries as a push does', () => {
  for (const kind of ['audit', 'prune']) {
    const parsed = parseEnvelope({
      version: 3,
      kind,
      accounts: {},
      opening_balances: [OPENING_ENTRY],
    });
    assert.equal(parsed.kind, kind);
    assert.deepEqual(parsed.openings, [OPENING_ENTRY]);
  }
});

test('a prune envelope passes the counts the person confirmed through, per account', () => {
  const parsed = parseEnvelope({
    version: 3,
    kind: 'prune',
    accounts: { 'act-1': [] },
    clear_empty: { 'act-1': 212 },
    confirmed: { 'act-2': 7 },
  });
  assert.deepEqual(parsed.clear_empty, { 'act-1': 212 });
  assert.deepEqual(parsed.confirmed, { 'act-2': 7 });
});

test('a prune envelope without the confirmed counts reads them as empty', () => {
  const parsed = parseEnvelope({ version: 3, kind: 'prune', accounts: {} });
  assert.deepEqual(parsed.clear_empty, {});
  assert.deepEqual(parsed.confirmed, {});
});

test('a push or audit envelope never carries confirmed counts, whatever it was sent', () => {
  for (const kind of ['push', 'audit']) {
    const parsed = parseEnvelope({
      version: 3,
      kind,
      accounts: {},
      clear_empty: { 'act-1': 5 },
      confirmed: { 'act-1': 5 },
    });
    assert.equal('clear_empty' in parsed, false, kind);
    assert.equal('confirmed' in parsed, false, kind);
  }
});

test('a malformed confirmed count on a prune is refused loudly, never read as absent', () => {
  for (const key of ['clear_empty', 'confirmed']) {
    for (const bad of [null, [], 'many', 5, { 'act-1': '212' }, { 'act-1': 1.5 }, { 'act-1': null }]) {
      assert.throws(
        () => parseEnvelope({ version: 3, kind: 'prune', accounts: {}, [key]: bad }),
        new RegExp(key),
        `${key} ${JSON.stringify(bad)}`,
      );
    }
  }
});

test('an empty envelope carries the rows the person was shown per account, and is its own kind', () => {
  const parsed = parseEnvelope({
    version: 3,
    kind: 'empty',
    empty_accounts: { 'act-1': 12, 'act-2': 0 },
    accounts: { 'act-9': [{ imported_id: 'k:0' }] },
  });
  assert.equal(parsed.kind, 'empty');
  assert.deepEqual(parsed.empty_accounts, { 'act-1': 12, 'act-2': 0 });
});

test('an empty envelope that was not told what the person saw is refused, never read as no ceiling', () => {
  const badCounts = [
    undefined,
    null,
    [],
    'all',
    5,
    { 'act-1': '12' },
    { 'act-1': 1.5 },
    { 'act-1': -1 },
    { 'act-1': null },
  ];
  for (const bad of badCounts) {
    assert.throws(
      () => parseEnvelope({ version: 3, kind: 'empty', empty_accounts: bad }),
      /empty_accounts/,
      JSON.stringify(bad),
    );
  }
});

test('an align carries a push and an audit and the ceilings and scope of its removal', () => {
  const parsed = parseEnvelope({
    version: 3,
    kind: 'align',
    provision: [{ canonical_id: 'a', label: 'A' }],
    accounts: { 'act-1': [{ imported_id: 'k:0' }] },
    transfers: [],
    opening_balances: [],
    history: ['h:0'],
    confirmed: { 'act-1': 3 },
    scope: { 'act-1': 'explained', 'act-2': 'all' },
  });

  assert.equal(parsed.kind, 'align');
  assert.deepEqual(parsed.history, ['h:0']);
  assert.deepEqual(parsed.confirmed, { 'act-1': 3 });
  assert.deepEqual(parsed.scope, { 'act-1': 'explained', 'act-2': 'all' });
  assert.equal(parsed.provision.length, 1);
});

test('an align with a missing or malformed scope or ceiling is refused, never read as everywhere', () => {
  const base = { version: 3, kind: 'align', accounts: {}, confirmed: {}, scope: {} };
  assert.doesNotThrow(() => parseEnvelope(base));
  for (const bad of [undefined, null, [], 'all', { 'act-1': true }, { 'act-1': 'some' }]) {
    assert.throws(() => parseEnvelope({ ...base, scope: bad }), /"scope" must be an object/, JSON.stringify(bad));
  }
  assert.throws(() => parseEnvelope({ ...base, confirmed: { 'act-1': 'many' } }), /"confirmed"/);
});

test('the history list is read on an audit, drops what is not an id, and is absent on a push', () => {
  const audit = parseEnvelope({
    version: 3,
    kind: 'audit',
    accounts: {},
    history: ['a:0', 5, '', null, 'b:0'],
  });
  assert.deepEqual(audit.history, ['a:0', 'b:0']);
  assert.deepEqual(parseEnvelope({ version: 3, kind: 'audit', accounts: {} }).history, []);
  assert.deepEqual(
    parseEnvelope({ version: 3, kind: 'audit', accounts: {}, history: 'nope' }).history,
    [],
  );
  const push = parseEnvelope({ version: 3, accounts: {}, history: ['a:0'] });
  assert.equal('history' in push, false);
});

test('the empty counts are read only on an empty, so a stray key cannot widen another kind', () => {
  for (const kind of ['push', 'audit', 'prune', 'marker']) {
    const parsed = parseEnvelope({ version: 3, kind, accounts: {}, empty_accounts: { 'act-1': 5 } });
    assert.equal('empty_accounts' in parsed, false, kind);
    assert.notEqual(parsed.kind, 'empty', kind);
  }
});
