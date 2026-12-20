/**
 * Why a request to the Actual server failed at the network.
 *
 * The Actual client reports every transport fault as the one word
 * "network-failure" and keeps the cause to itself.
 * Pushes failed that way for 39 days (2026-11-10 to 2026-12-20) while the
 * server answered other machines, and neither the page nor the container log
 * could say whether the name did not resolve, the port refused, or the
 * certificate was not trusted.
 *
 * The phrase carries the cause's code and never the address:
 * results are read on a page, and the address is deployment configuration.
 */

//: Long enough for a slow lookup, short enough not to hold the queue.
const PROBE_MS = 10_000;

export async function reachability(serverURL, fetchImpl = fetch) {
  const target = `${serverURL.replace(/\/+$/, '')}/info`;
  try {
    const response = await fetchImpl(target, { signal: AbortSignal.timeout(PROBE_MS) });
    return `the Actual server answered ${response.status}, so its address is reachable`;
  } catch (error) {
    const code = error?.cause?.code ?? error?.code ?? (error?.name === 'TimeoutError' ? 'timeout' : null);
    return `the Actual server could not be reached (${code ?? 'no cause given'})`;
  }
}

/** A failed result whose reason is a network failure, with the cause added. */
export async function explainNetworkFailure(result, serverURL, fetchImpl = fetch) {
  if (result.ok || !serverURL || !/network-failure/.test(String(result.error ?? ''))) {
    return result;
  }
  return { ...result, error: `${result.error} - ${await reachability(serverURL, fetchImpl)}` };
}
