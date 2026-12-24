/**
 * Whose text the composer holds. Each session has a draft of its own; a resumed conversation
 * runs in a new session and takes the draft of the one before it along. Pure; no DOM.
 */

import type { ViewState } from './viewState';

/** The session a composer text belongs to. */
export interface DraftOwner {
  /** The key of the draft: the id of the session in view, "_" without one. */
  key: string;
  /** The conversation of that session, or `null` if it is not known. */
  conversation: string | null;
}

/**
 * Name the session the composer text belongs to.
 *
 * @param state The view state.
 * @returns The attached session, else the one still in view, else the key "_".
 */
export function draftOwner(state: ViewState): DraftOwner {
  return { key: state.sessions.attachedId ?? state.session.sessionId ?? '_', conversation: state.session.claudeSessionId };
}

/**
 * Decide whether the text in the composer goes along when another session comes into view.
 *
 * @param from The session the text was written for.
 * @param to The session in view now.
 * @param drafts The stored drafts by key.
 * @returns True if `to` is another session of the same conversation and has no draft of its
 *   own. False for any other session: its own draft, or an empty composer, is shown.
 */
export function draftFollows(from: DraftOwner, to: DraftOwner, drafts: Readonly<Record<string, string>>): boolean {
  return from.key !== to.key && from.conversation !== null && from.conversation === to.conversation && !Object.hasOwn(drafts, to.key);
}
