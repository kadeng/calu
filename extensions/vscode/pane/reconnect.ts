/**
 * Starts the pane's bridge again after its connection broke (PLAN.md D398).
 *
 * The WebSocket of the pane ends whenever the way to `calu web` does: a phone that changes its
 * network, an SSH tunnel that is restored, a restarted `calu web`. The session goes on meanwhile,
 * and `ChatHost` attaches it again as soon as the bridge runs.
 *
 *     status "exited" / "error" ── mayRetry()? ── no ──► nothing (a person has to act)
 *                                     │ yes
 *                                     ▼
 *                    wait RETRY_MS[attempt] ── or now(): the page is visible, the network is back
 *                                     ▼
 *                              ensureStarted() ──► "running": the next loss waits RETRY_MS[0] again
 *                                              └─► "error":   the next, longer wait
 *     status "stopped" (a person stopped or restarts the bridge) ──► the wait ends
 */

import type { BridgeCore } from '../src/host/bridgeCore';

/** The waits before the first, second, ... attempt, in milliseconds; the last one repeats. */
export const RETRY_MS: readonly number[] = [1000, 2000, 5000, 10_000, 30_000];

/** Restarts one bridge after an end that nobody asked for. */
export class Reconnector {
  private timer: ReturnType<typeof setTimeout> | undefined;
  private attempts = 0;
  private readonly subscription: { dispose(): void };

  /**
   * Begin to follow the bridge's status.
   *
   * @param bridge The bridge.
   * @param mayRetry Asked after each loss and each failed start. False means that a person has to
   *   act first, for example because they cancelled the question for the password.
   */
  constructor(
    private readonly bridge: Pick<BridgeCore, 'onStatus' | 'ensureStarted'>,
    private readonly mayRetry: () => boolean,
  ) {
    this.subscription = bridge.onStatus(({ status }) => {
      this.cancel();
      if (status === 'running') this.attempts = 0;
      if ((status === 'exited' || status === 'error') && this.mayRetry()) {
        const wait = RETRY_MS[Math.min(this.attempts, RETRY_MS.length - 1)];
        this.attempts += 1;
        this.timer = setTimeout(() => this.start(), wait);
      }
    });
  }

  /**
   * Make the attempt that waits now. Does nothing if none waits.
   *
   * @returns Nothing.
   */
  now(): void {
    if (this.timer !== undefined) this.start();
  }

  /**
   * End the wait and stop following the bridge.
   *
   * @returns Nothing.
   */
  dispose(): void {
    this.cancel();
    this.subscription.dispose();
  }

  /**
   * End the wait, if there is one.
   *
   * @returns Nothing.
   */
  private cancel(): void {
    clearTimeout(this.timer);
    this.timer = undefined;
  }

  /**
   * Start the bridge. A failure arrives as the status "error", which begins the next wait.
   *
   * @returns Nothing.
   */
  private start(): void {
    this.cancel();
    void this.bridge.ensureStarted().catch(() => undefined);
  }
}
