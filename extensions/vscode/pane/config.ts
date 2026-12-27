/**
 * The pane's configuration, which is the parts of the address's fragment, and the key of a
 * `calu web` login in this origin. The functions are pure apart from the storage they are given.
 *
 *     /pane#dir=/home/me/project&session=4f1c  ──readPaneConfig──►
 *         {dir: "/home/me/project", session: "4f1c"}
 *     ──keptFragment──►  "#dir=%2Fhome%2Fme%2Fproject&session=4f1c"
 *
 * A pane in a frame of another site gets neither the cookie nor the key of a login. It asks for
 * the password of `calu web` and sends it in its WebSocket's subprotocol (`loginProtocols`).
 * The password stays in the page's memory and is never stored (PLAN.md D279).
 */

/** What the pane was opened with. */
export interface PaneConfig {
  /** The project folder for the bridge (`#dir=`), or "" for the folder `calu web` runs in. */
  dir: string;
  /** The session to attach to first (`#session=`, a session id of this machine), or "" for
   * the session of the folder. The links of `calu web`'s sessions list carry it. */
  session: string;
}

/**
 * Read the pane's address.
 *
 * @param hash The address's fragment, e.g. "#dir=/home/me/project&session=4f1c".
 * @returns The dir and the session, "" for a missing one.
 */
export function readPaneConfig(hash: string): PaneConfig {
  const params = new URLSearchParams(hash.replace(/^#/, ''));
  return { dir: params.get('dir') ?? '', session: params.get('session') ?? '' };
}

/**
 * Read the key of this browser's login to `calu web`. Read it for every connection: a sign-in
 * after a restart of `calu web` brings a new one.
 *
 * @param local The origin's local storage (may be unavailable).
 * @returns The key, or "" without a login or where the browser blocks the storage.
 */
export function loginKey(local: Storage | undefined): string {
  try {
    return local?.getItem('calu-key') ?? '';
  } catch {
    return '';
  }
}

/**
 * Build the fragment the address keeps: the known parts only (an old `#token=` goes).
 *
 * @param config The pane's config.
 * @returns "#dir=...&session=...", the parts that are set, or "".
 */
export function keptFragment(config: PaneConfig): string {
  const kept = new URLSearchParams();
  if (config.dir) kept.set('dir', config.dir);
  if (config.session) kept.set('session', config.session);
  const text = kept.toString();
  return text ? `#${text}` : '';
}

/**
 * Encode text as base64url without padding (the characters a WebSocket subprotocol allows).
 *
 * @param text Any text.
 * @returns The UTF-8 bytes of `text` in base64url, e.g. "p&ss" -> "cCZzcw".
 */
export function base64url(text: string): string {
  let binary = '';
  for (const byte of new TextEncoder().encode(text)) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/**
 * Build the WebSocket subprotocols that carry the pane's login.
 *
 * @param key The key of this browser's login (`loginKey`), or "".
 * @param password The password a person typed into the pane, or undefined.
 * @returns "calu" (the answer `calu web` accepts with), then `calu.key.<key>` if the browser
 *   has a login, then `calu.password.<base64url>` if a password was typed. `calu web` tries
 *   the key first.
 */
export function loginProtocols(key: string, password?: string): string[] {
  const protocols = ['calu'];
  if (key) protocols.push(`calu.key.${key}`);
  if (password !== undefined) protocols.push(`calu.password.${base64url(password)}`);
  return protocols;
}
