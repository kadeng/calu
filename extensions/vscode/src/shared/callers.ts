/**
 * The tree "Callers and Callees" (`calu.showCallers`), without `vscode`: what the bridge's
 * answer to `ide.codalu.uses` looks like, and the rows it becomes.
 *
 *     Callers (2)                    who uses the unit; a row opens to its own callers
 *       nightly   jobs.py:17  return keep(opened(path), None, ...)
 *     Unclear (1)                    codalu cannot tell whether the place uses the unit
 *     Callees (3)                    what the unit uses in the project; opens to its own callees
 *     Not resolved (1)               libraries, and values whose type the code does not show
 */

/** What to list: who uses a unit, or what it uses. */
export type Direction = 'callers' | 'callees';

/** A place in a file. */
export interface Place {
  /** Absolute path. */
  path: string;
  /** 1-based line. */
  line: number;
  /** 0-based column; absent for a definition. */
  column?: number;
}

/** A place that uses the unit, or may use it. */
export interface CallerPlace extends Place {
  /** The function, method or class the place stands in; "" for a file's top level. */
  unit: string;
  /** codalu's word for the use, such as "call" or "construct". */
  kind: string;
  /** The text of the line. */
  text: string;
  /** Why the place is unclear, or through which declaration it reaches the unit; else "". */
  reason: string;
}

/** Params of `ide.codalu.uses`. */
export interface IdeCodaluUsesParams {
  /** The file, absolute or relative to the workspace. */
  path: string;
  /** 1-based line inside the unit. */
  line: number;
  /** The file's text in the editor, if it has unsaved changes. */
  text?: string;
  /** One of the two lists; both if absent. */
  direction?: Direction;
}

/** Result of `ide.codalu.uses`. */
export interface IdeCodaluUsesResult {
  unit: { name: string; path: string; line: number };
  callers: CallerPlace[];
  unclear: CallerPlace[];
  callees: (Place & { name: string; signature: string })[];
  /** Expressions of the unit that codalu resolved to nothing in the project. */
  unresolved: (Place & { expression: string })[];
  /** Sentences that say where the answer is incomplete. */
  notes: string[];
}

/** One row of the tree. */
export interface CallerRow {
  /** Chooses the icon. */
  kind: 'group' | 'caller' | 'unclear' | 'callee' | 'unresolved' | 'note';
  label: string;
  description: string;
  tooltip: string;
  /** Where a click goes. */
  place?: Place;
  /** The rows below a group. */
  children?: CallerRow[];
  /** What to ask for when a row is opened; a row with neither this nor `children` has no arrow. */
  more?: { path: string; line: number; direction: Direction };
  /** Whether a group starts closed. */
  closed?: boolean;
}

/**
 * Name a place for a row.
 *
 * @param place The place.
 * @param shorten Makes an absolute path relative to the workspace.
 * @returns E.g. "src/shop/jobs.py:17".
 */
export function placeLabel(place: Place, shorten: (path: string) => string): string {
  return `${shorten(place.path)}:${place.line}`;
}

/**
 * Build the row of a place that uses the unit or may use it.
 *
 * @param found The place.
 * @param kind "caller" or "unclear".
 * @param shorten Makes an absolute path relative to the workspace.
 * @returns The row; it opens to the callers of the function around the place, unless the place
 *   is at a file's top level, which nothing calls.
 */
function usingRow(found: CallerPlace, kind: 'caller' | 'unclear', shorten: (path: string) => string): CallerRow {
  const use = found.kind === 'call' ? '' : ` (${found.kind})`;
  return {
    kind,
    label: found.unit || '(top level)',
    description: `${placeLabel(found, shorten)}${use}  ${found.text}`,
    tooltip: [found.text, found.reason && (kind === 'unclear' ? `Unclear: ${found.reason}` : `Through another declaration: ${found.reason}`)]
      .filter(Boolean)
      .join('\n\n'),
    place: found,
    more: found.unit ? { path: found.path, line: found.line, direction: 'callers' } : undefined,
  };
}

/**
 * Build a group.
 *
 * @param label Its name; the number of rows is added.
 * @param tooltip What the group holds.
 * @param children Its rows.
 * @param closed Whether it starts closed.
 * @returns The row of the group.
 */
function group(label: string, tooltip: string, children: CallerRow[], closed: boolean): CallerRow {
  return { kind: 'group', label: `${label} (${children.length})`, description: '', tooltip, children, closed };
}

/**
 * Build a row that only says something.
 *
 * @param text The sentence.
 * @returns The row.
 */
export function noteRow(text: string): CallerRow {
  return { kind: 'note', label: text, description: '', tooltip: text };
}

/**
 * Build the rows below the unit the user asked about.
 *
 * @param answer The bridge's answer, with both lists.
 * @param shorten Makes an absolute path relative to the workspace.
 * @returns The groups "Callers" and "Callees", which are shown also when they are empty, and
 *   "Unclear" and "Not resolved", closed and only if they have rows. Notes come last.
 */
export function rootRows(answer: IdeCodaluUsesResult, shorten: (path: string) => string): CallerRow[] {
  const rows = [group('Callers', `Places that use ${answer.unit.name}`, answer.callers.map((c) => usingRow(c, 'caller', shorten)), false)];
  if (answer.unclear.length) rows.push(unclearGroup(answer, shorten));
  rows.push(group('Callees', `Functions, methods and classes of the project that ${answer.unit.name} uses`, calleeRows(answer, shorten), false));
  if (answer.unresolved.length) {
    const open = answer.unresolved.map((u): CallerRow => ({ kind: 'unresolved', label: u.expression, description: `line ${u.line}`, tooltip: u.expression, place: u }));
    rows.push(group('Not resolved', 'Code from outside the project, or a value whose type the code does not show', open, true));
  }
  return [...rows, ...answer.notes.map(noteRow)];
}

/**
 * Build the rows below a caller or a callee that was opened.
 *
 * @param answer The answer for that function, in one direction.
 * @param direction The direction asked for.
 * @param shorten Makes an absolute path relative to the workspace.
 * @returns The rows, without the group of that direction; one note if there is nothing. The
 *   answer's `notes`, which say where the list is incomplete, come last. `unresolved` is left out.
 */
export function moreRows(answer: IdeCodaluUsesResult, direction: Direction, shorten: (path: string) => string): CallerRow[] {
  const rows = direction === 'callees' ? calleeRows(answer, shorten) : answer.callers.map((c) => usingRow(c, 'caller', shorten));
  if (direction === 'callers' && answer.unclear.length) rows.push(unclearGroup(answer, shorten));
  if (!rows.length) rows.push(noteRow(direction === 'callees' ? 'It uses nothing else in the project.' : 'codalu found no callers.'));
  return [...rows, ...answer.notes.map(noteRow)];
}

/** Builds the closed group of the unclear places of an answer. */
function unclearGroup(answer: IdeCodaluUsesResult, shorten: (path: string) => string): CallerRow {
  const rows = answer.unclear.map((c) => usingRow(c, 'unclear', shorten));
  return group('Unclear', `codalu cannot tell whether these places use ${answer.unit.name}`, rows, true);
}

/** Builds one row per callee of an answer; each opens to its own callees. */
function calleeRows(answer: IdeCodaluUsesResult, shorten: (path: string) => string): CallerRow[] {
  return answer.callees.map((c) => ({
    kind: 'callee',
    label: c.name,
    description: placeLabel(c, shorten),
    tooltip: c.signature || c.name,
    place: c,
    more: { path: c.path, line: c.line, direction: 'callees' },
  }));
}
