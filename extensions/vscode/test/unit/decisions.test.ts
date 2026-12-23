// A PASS that nobody judged (the level without checkers) is shown as UNJUDGED, live and from
// the record; everything else keeps its decision.
import { describe, expect, it } from 'vitest';
import { decisionKind } from '../../src/shared/chatModel';
import { UNJUDGED, shownDecision } from '../../src/shared/decisions';
import { historyEntries } from '../../src/shared/history';
import { applyEvent, checkerLabel, initialViewState, own } from '../../src/shared/viewState';

describe('shownDecision', () => {
  it('names a PASS with judged false UNJUDGED, in any case', () => {
    expect(shownDecision('PASS', false)).toBe(UNJUDGED);
    expect(shownDecision('pass', false)).toBe(UNJUDGED);
  });

  it('keeps every other decision, and a PASS without judged or with judged true', () => {
    expect(shownDecision('PASS', undefined)).toBe('PASS');
    expect(shownDecision('PASS', true)).toBe('PASS');
    expect(shownDecision('deny', false)).toBe('DENY');
    expect(shownDecision('ESCALATE', false)).toBe('ESCALATE');
  });

  it('gives UNJUDGED a chip of its own', () => {
    expect(decisionKind(UNJUDGED)).toBe('unjudged');
    expect(decisionKind('PASS')).toBe('pass');
  });
});

describe('a PASS that nobody judged in the chat', () => {
  const check = (extra: Record<string, unknown>) =>
    applyEvent(initialViewState(), {
      method: 'check.result',
      params: { tool_use_id: 't1', tool_name: 'Edit', route: 'edit', decision: 'PASS', reason: '', step_summary: '', ...extra },
    });

  it('is UNJUDGED live when check.result says judged false', () => {
    expect(own(check({ judged: false }).tools, 't1')?.check?.decision).toBe(UNJUDGED);
  });

  it('names no checker and offers no instructions of one, since none ran', () => {
    const unjudged = own(check({ judged: false }).tools, 't1')!.check!;
    expect([checkerLabel(unjudged.route, unjudged.decision), unjudged.checkerRoute]).toEqual(['No checker', '']);
    const judged = own(check({}).tools, 't1')!.check!;
    expect([checkerLabel(judged.route, judged.decision), judged.checkerRoute]).toEqual(['Edit checker', 'edit']);
  });

  it('stays PASS when check.result says nothing about it (an older server)', () => {
    expect(own(check({}).tools, 't1')?.check?.decision).toBe('PASS');
  });

  it('is UNJUDGED when it comes back from the record', () => {
    const raw = {
      claude_session_id: 'c',
      turns: [{ index: 1, prompt_uuid: 'u1', user_inputs: ['edit it'], steps: [], answer: 'Done.', ended_at: '2026-12-04T10:00:00Z' }],
      steps: [
        { seq: 1, turn: 1, tool_use_id: 's1', tool_name: 'Edit', tool_input: {}, decision: 'pass', judged: false },
        { seq: 2, turn: 1, tool_use_id: 's2', tool_name: 'Read', tool_input: {}, decision: 'pass' },
      ],
    };
    const covered = { uuids: new Set<string>(), inputs: new Set<string>(), toolUseIds: new Set<string>() };
    const steps = historyEntries(raw, covered).entries.filter((e) => e.kind === 'step');
    expect(steps.map((s) => (s.kind === 'step' ? s.decision : null))).toEqual([UNJUDGED, 'PASS']);
  });
});
