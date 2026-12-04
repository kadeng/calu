// The temporary rule of an escalation card goes with a decision only after the user ticked
// "Create this temporary rule"; a checker's suggestion alone is never added.
import { describe, expect, it } from 'vitest';
import type { EscalationView } from '../../src/shared/viewState';
import { draftOf, ruleToSend, type Ctx } from '../../webview/items';

/** An escalation with a suggested rule and no questions, as far as `draftOf` reads it. */
const esc = { key: 'e1', suggestedRule: 'Claude may run the database tests.', questions: [] } as unknown as EscalationView;

describe('the temporary rule of an escalation card', () => {
  it('starts with the suggestion in the field and the box not ticked, so nothing is sent', () => {
    const ctx = { escDrafts: {} } as unknown as Ctx;
    const draft = draftOf(ctx, esc);
    expect(draft.rule).toBe('Claude may run the database tests.');
    expect(draft.ruleOn).toBe(false);
    expect(ruleToSend(draft)).toBeUndefined();
  });

  it('is sent with its duration and scope once the box is ticked', () => {
    const draft = draftOf({ escDrafts: {} } as unknown as Ctx, esc);
    draft.ruleOn = true;
    draft.ruleFor = '3d';
    draft.ruleScope = 'project';
    expect(ruleToSend(draft)).toEqual({ text: 'Claude may run the database tests.', duration: '3d', scope: 'project' });
  });

  it('is not sent when the box is ticked but the field holds only white space', () => {
    const draft = draftOf({ escDrafts: {} } as unknown as Ctx, esc);
    draft.ruleOn = true;
    draft.rule = '   ';
    expect(ruleToSend(draft)).toBeUndefined();
  });

  it('keeps the ticked box when the card is rebuilt from the same drafts', () => {
    const ctx = { escDrafts: {} } as unknown as Ctx;
    draftOf(ctx, esc).ruleOn = true;
    expect(draftOf(ctx, esc).ruleOn).toBe(true);
  });
});
