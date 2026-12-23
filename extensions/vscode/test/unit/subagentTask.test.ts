// A subagent after an attach whose replay no longer holds the Agent call that launched it.
// The session's list of subagents still carries the task (`AgentInfo.task`). The head card
// can tell that the launch was not seen (`launchSeen`).
import { describe, expect, it } from 'vitest';
import { applyEvents, initialViewState, type ViewEvent } from '../../src/shared/viewState';
import { agentStatus, launchSeen, type Ctx } from '../../webview/items';

const listed = { agent_id: 'call-1', description: 'Find the bug', background: true, status: 'running', task: 'Find the bug in the bus.' };

/** The attach of a session whose snapshot lists one subagent; `events` is what the replay holds. */
function attach(events: ViewEvent[]): ViewEvent {
  return {
    method: 'ui.attached',
    params: { session_id: 's1', initialize: { workspace: '/w' }, snapshot: { state: 'running', agents: [listed] }, events },
  };
}

describe('a subagent whose launch the replay no longer holds', () => {
  it('keeps the task from the list of subagents, and its launch counts as not seen', () => {
    const state = applyEvents(initialViewState(), [attach([])]);
    expect(state.agents.find((a) => a.agent_id === 'call-1')?.task).toBe('Find the bug in the bus.');
    expect(state.subagents['call-1']).toBeUndefined();
    expect(launchSeen('call-1', { view: state } as unknown as Ctx)).toBe(false);
  });

  it('counts as seen when the replay holds the Agent call', () => {
    const launch: ViewEvent = {
      method: 'tool.use',
      params: { tool_use_id: 'call-1', name: 'Agent', input: { description: 'Find the bug', prompt: 'Find the bug in the bus.' }, agent_id: null },
    };
    const state = applyEvents(initialViewState(), [attach([launch])]);
    expect(state.subagents['call-1']?.task).toBe('Find the bug in the bus.');
    expect(launchSeen('call-1', { view: state } as unknown as Ctx)).toBe(true);
  });

  it('counts as seen for a call of another agent too, but not for one from the record only', () => {
    const call = { tool_use_id: 'call-1', name: 'invoke_subagent', kind: 'agent_start', input: { Subagents: [] } };
    const live = applyEvents(initialViewState(), [attach([{ method: 'tool.use', params: { ...call, agent_id: null } }])]);
    expect(launchSeen('call-1', { view: live } as unknown as Ctx)).toBe(true);
    const step = { turn: 1, tool_use_id: 'call-1', tool_name: 'invoke_subagent', kind: 'agent_start', tool_input: {} };
    const history = { turns: [{ index: 1, user_inputs: ['go'], steps: [], answer: '' }], steps: [step] };
    const recorded = applyEvents(initialViewState(), [attach([]), { method: 'ui.history', params: { session_id: 's1', history } }]);
    expect(recorded.tools['call-1']?.stored).toBeDefined();
    expect(launchSeen('call-1', { view: recorded } as unknown as Ctx)).toBe(false);
  });
});

describe('what the checker refused', () => {
  const launch: ViewEvent = {
    method: 'tool.use',
    params: { tool_use_id: 'call-1', name: 'Agent', input: { description: 'Find the bug', prompt: 'p' }, agent_id: null },
  };
  const check = (decision: string, extra: Record<string, unknown> = {}): ViewEvent => ({
    method: 'check.result',
    params: { tool_use_id: 'call-1', agent_id: 'call-1', tool_name: 'Agent', route: 'subagent', decision, reason: '', ...extra },
  });

  it('a refused task leaves no tab and does not count as running', () => {
    const asked = applyEvents(initialViewState(), [attach([]), { method: 'agents.update', params: { agents: [] } }, { method: 'ui.clear', params: {} }, launch]);
    expect(agentStatus(asked.tools['call-1'], undefined)).toBe('running');
    const state = applyEvents(asked, [
      check('DENY', { agent_id: null, reason: 'out of scope' }),
      { method: 'tool.result', params: { tool_use_id: 'call-1', agent_id: null, is_error: true, content: 'refused' } },
    ]);
    expect(state.agents).toEqual([]);
    expect(agentStatus(state.tools['call-1'], undefined)).toBe('failed');
  });

  it('a refused report stays DENY after the empty result that follows it passed', () => {
    const state = applyEvents(initialViewState(), [attach([]), launch, check('PASS'), check('DENY', { reason: 'not for Claude' }), check('PASS')]);
    expect(state.tools['call-1'].check).toMatchObject({ decision: 'DENY', reason: 'not for Claude' });
    // A refusal replaces an earlier pass.
    expect(applyEvents(initialViewState(), [launch, check('PASS'), check('DENY')]).tools['call-1'].check?.decision).toBe('DENY');
  });
});
