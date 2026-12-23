// The actions below the user's own message: what their tooltips say before the user clicks.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { applyEvents, initialViewState, MAIN } from '../../src/shared/viewState';
import { renderItem, type Ctx } from '../../webview/items';

/** The few parts of a DOM element that `renderItem` uses for a user message without images. */
class FakeElement {
  className = '';
  textContent = '';
  disabled = false;
  title = '';
  dataset: Record<string, string> = {};
  attributes: Record<string, string> = {};
  children: FakeElement[] = [];
  classList = { add: (): void => undefined };

  setAttribute(name: string, value: string): void {
    if (name === 'title') this.title = value;
    this.attributes[name] = value;
  }

  append(...nodes: (FakeElement | string)[]): void {
    this.children.push(...nodes.filter((node) => typeof node !== 'string'));
  }

  /** All elements below this one, in document order. */
  all(): FakeElement[] {
    return this.children.flatMap((child) => [child, ...child.all()]);
  }
}

/** Render a user message of the given turn and return its "Fork from here" button. */
function forkButton(turn: number): FakeElement {
  const view = { ...applyEvents(initialViewState(), [{ method: 'user.input', params: { text: 'Go on', source: 'user' } }]), turnBase: turn - 1 };
  const message = view.items[MAIN]!.find((item) => item.kind === 'user')!;
  const ctx = { view, attached: true, expanded: new Set() } as unknown as Ctx;
  const box = renderItem({ ...message, turn } as typeof message, ctx) as unknown as FakeElement;
  return box.all().find((node) => node.attributes['aria-label'] === 'Fork from here')!;
}

describe('"Fork from here" below a message', () => {
  beforeEach(() => {
    vi.stubGlobal('document', { createElement: () => new FakeElement(), createElementNS: () => new FakeElement() });
  });
  afterEach(() => vi.unstubAllGlobals());

  it('says that this session stops: no confirmation follows the click', () => {
    const fork = forkButton(2);
    expect(fork.disabled).toBe(false);
    expect(fork.title).toBe(
      'Fork from here: a new session continues from before this turn (files are not reverted). ' +
        'This session stops when the new one starts, unless serve.one_session_per_directory is off.',
    );
  });

  it('says for the first message why nothing can be forked', () => {
    const fork = forkButton(1);
    expect(fork.disabled).toBe(true);
    expect(fork.title).toMatch(/^This is the first message of the conversation/);
  });
});
