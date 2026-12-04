// The decision a tool row shows. On the level without checkers, calu skips the check and the
// step passes unjudged (`check.result.judged`, `StoredStep.judged` false). Such a PASS is shown
// as "UNJUDGED", so that it does not read as an approval.

/** The decision shown for a PASS that nobody judged. */
export const UNJUDGED = 'UNJUDGED';

/**
 * Name the decision a tool row shows.
 *
 * @param decision The decision of a `check.result` or a stored step, in any case ("PASS",
 *   "pass", ...).
 * @param judged The event's or the stored step's `judged`; only `false` counts as unjudged (an
 *   older server sends none).
 * @returns `UNJUDGED` for a PASS with `judged` false; otherwise `decision` in upper case.
 */
export function shownDecision(decision: string, judged: unknown): string {
  const upper = decision.toUpperCase();
  return upper === 'PASS' && judged === false ? UNJUDGED : upper;
}
