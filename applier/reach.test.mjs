import test from 'node:test';
import assert from 'node:assert/strict';

import { explainNetworkFailure, reachability } from './reach.mjs';

const URL = 'https://actual.example.com:5006';

function refusing(code) {
  return async () => {
    throw new TypeError('fetch failed', { cause: Object.assign(new Error('x'), { code }) });
  };
}

test('Reachability_WhenTheNameDoesNotResolve_NamesTheLookupFailure', async () => {
  assert.equal(
    await reachability(URL, refusing('ENOTFOUND')),
    'the Actual server could not be reached (ENOTFOUND)',
  );
});

test('Reachability_WhenTheConnectionIsRefused_NamesTheRefusal', async () => {
  assert.equal(
    await reachability(URL, refusing('ECONNREFUSED')),
    'the Actual server could not be reached (ECONNREFUSED)',
  );
});

test('Reachability_WhenTheCertificateIsNotTrusted_NamesTheCertificateFault', async () => {
  assert.equal(
    await reachability(URL, refusing('UNABLE_TO_VERIFY_LEAF_SIGNATURE')),
    'the Actual server could not be reached (UNABLE_TO_VERIFY_LEAF_SIGNATURE)',
  );
});

test('Reachability_WhenTheFailureCarriesNoCode_SaysSoWithoutQuotingIt', async () => {
  const phrase = await reachability(URL, async () => {
    throw new Error(`could not reach ${URL}`);
  });

  assert.equal(phrase, 'the Actual server could not be reached (no cause given)');
});

test('Reachability_WhenTheServerAnswers_SaysTheAddressIsReachable', async () => {
  const asked = [];
  const phrase = await reachability(`${URL}/`, async (url) => {
    asked.push(url);
    return { status: 200 };
  });

  assert.equal(phrase, 'the Actual server answered 200, so its address is reachable');
  assert.deepEqual(asked, [`${URL}/info`]);
});

test('Reachability_WhenTheServerAnswersAnError_GivesTheStatus', async () => {
  assert.equal(
    await reachability(URL, async () => ({ status: 502 })),
    'the Actual server answered 502, so its address is reachable',
  );
});

test('NetworkFailure_WhenAPushFailsAtTheNetwork_TheReasonGainsTheCause', async () => {
  const result = { ok: false, error: 'Authentication failed: network-failure' };

  const explained = await explainNetworkFailure(result, URL, refusing('EAI_AGAIN'));

  assert.equal(
    explained.error,
    'Authentication failed: network-failure - the Actual server could not be reached (EAI_AGAIN)',
  );
  assert.ok(!explained.error.includes('example.com'));
});

test('NetworkFailure_WhenThePushFailedForAnotherReason_NothingIsAskedOrAdded', async () => {
  const result = { ok: false, error: 'budget is behind the server' };
  let asked = 0;

  const explained = await explainNetworkFailure(result, URL, async () => {
    asked += 1;
    return { status: 200 };
  });

  assert.deepEqual(explained, result);
  assert.equal(asked, 0);
});

test('NetworkFailure_WhenThePushSucceeded_NothingIsAskedOrAdded', async () => {
  const result = { ok: true, added: 3 };

  assert.deepEqual(await explainNetworkFailure(result, URL, refusing('ENOTFOUND')), result);
});

test('NetworkFailure_WhenNoAddressIsConfigured_TheReasonIsLeftAsItWas', async () => {
  const result = { ok: false, error: 'Authentication failed: network-failure' };

  assert.deepEqual(await explainNetworkFailure(result, '', refusing('ENOTFOUND')), result);
});
