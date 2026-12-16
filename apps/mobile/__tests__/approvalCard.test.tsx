/**
 * The approval card rules (Phase 12 slice 3): one test per rule. The
 * security eval `evals/security/test_approval_card_evals.py` checks that
 * each rule keeps its test here, by name.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { readFileSync } from 'fs';
import { join } from 'path';
import type { ReactElement } from 'react';
import type { ReactTestRendererJSON } from 'react-test-renderer';

import type { Approval, ApiClient, Me, Verification } from '@/api/client';
import { ApprovalCard, CONFIRM_TEXT, NOT_YET, SEE_ALL } from '@/approvals/ApprovalCard';
import { ApprovalSummary } from '@/approvals/ApprovalSummary';
import { diffFields } from '@/approvals/diff';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';

import ApprovalsScreen from '../app/(tabs)/approvals';
import ApprovalScreen from '../app/approval/[id]';
import { scrollCardToEnd, showWholeCard } from '../testing/approvalCard';

const mockPush = jest.fn();
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush, back: jest.fn(), replace: jest.fn(), canGoBack: () => true }),
  useLocalSearchParams: () => ({ id: 'a1' }),
  Stack: { Screen: () => null },
  router: { back: jest.fn(), replace: jest.fn(), canGoBack: () => true },
}));

const CHECKED: Verification = {
  stakes: 'routine',
  passed: true,
  confidence: 'high',
  levels: [
    { level: 'L1', passed: true, problems: [], flags: [] },
    { level: 'L3', passed: true, problems: [], flags: [] },
  ],
  claims: [{ ref: 'F1', sources: [{ ref: 'task:t1', kind: 'task', link: '/task/t1', created_at: null }] }],
};

const card = (over: Partial<Approval> = {}): Approval => ({
  id: 'a1',
  task_id: null,
  action: 'email.draft.create',
  target: 'Draft to bills@power.example',
  summary: 'Create a Gmail draft reply (not sent)',
  risk: 'medium',
  status: 'pending',
  created_at: '2026-12-05T10:00:00Z',
  expires_at: '2026-12-06T10:00:00Z',
  decided_at: null,
  payload: { to: 'bills@power.example', subject: 'Re: Your bill', body: 'I will pay Friday.' },
  exec_status: 'none',
  executable: true,
  verification: CHECKED,
  ...over,
});

function texts(node: ReactTestRendererJSON | ReactTestRendererJSON[] | null): string[] {
  if (!node) return [];
  if (Array.isArray(node)) return node.flatMap(texts);
  const own = (node.children ?? []).filter((c): c is string => typeof c === 'string').join('');
  const inner = (node.children ?? []).flatMap((c) => (typeof c === 'string' ? [] : texts(c)));
  return own ? [own, ...inner] : inner;
}

/** Where ``text`` first appears on screen, in reading order. */
function at(text: string): number {
  const all = texts(screen.toJSON()).join('\n');
  const i = all.indexOf(text);
  if (i < 0) throw new Error(`not on screen: ${text}`);
  return i;
}

const approveButton = () => screen.getByRole('button', { name: /^Approve: / });

describe('approval card rules', () => {
  it('rule: risk, verifier result, diff, what will not happen and expiry are above the buttons', async () => {
    await render(<ApprovalCard approval={card()} onApprove={jest.fn()} onReject={jest.fn()} />);
    const button = at('Approve with passkey');
    for (const shown of [
      'Medium risk',
      'Research verified · L1, L3 · high confidence',
      'To',
      '+ bills@power.example',
      'Subject',
      '+ Re: Your bill',
      'Body',
      '+ I will pay Friday.',
      'Draft only. Not sent.',
      'Expires ',
    ]) {
      expect(at(shown)).toBeLessThan(button);
    }
    // Nothing to expand: the diff is on screen, not behind a toggle.
    expect(screen.getByTestId('approval-diff')).toBeTruthy();
  });

  it('rule: the risk is a word, never colour alone', async () => {
    for (const [risk, word] of [
      ['low', 'Low risk'],
      ['medium', 'Medium risk'],
      ['high', 'High risk'],
    ] as const) {
      await render(<ApprovalCard approval={card({ risk })} />);
      expect(screen.getByText(word)).toBeTruthy();
    }
  });

  it('rule: the verifier result has its sources one tap away', async () => {
    await render(<ApprovalCard approval={card()} />);
    await act(async () => {
      await fireEvent.press(screen.getByRole('button', { name: 'Show sources (1)' }));
    });
    expect(await screen.findByRole('header', { name: 'Sources (1)' })).toBeTruthy();
    expect(screen.getByText('Verified (L1, L3), high confidence')).toBeTruthy();
  });

  it('rule: a proposal with no verification says "Not verified" plainly', async () => {
    await render(<ApprovalCard approval={card({ verification: null })} />);
    expect(screen.getByText('Not verified')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Show sources/ })).toBeNull();
  });

  it('rule: a failed verification says so', async () => {
    const failed = { ...CHECKED, passed: false, confidence: 'low' as const };
    await render(<ApprovalCard approval={card({ verification: failed })} />);
    expect(screen.getByText("Research didn't pass verification · L1, L3 · low confidence")).toBeTruthy();
  });

  it('rule: the diff shows every field the executor will send, labelled', () => {
    const fields = diffFields(
      card({
        payload: {
          to: 'a@b.example',
          subject: 'S',
          body: 'line one\nline two',
          thread_id: 't9',
          in_reply_to: '<m@x>',
          // A field this app has no label for is still shown, by its name.
          surprise_field: 'kept',
        },
      }),
    );
    expect(fields.map((f) => f.label)).toEqual([
      'To',
      'Subject',
      'Body',
      'In thread',
      'In reply to',
      'Surprise field',
    ]);
    expect(fields.find((f) => f.label === 'Body')?.lines).toEqual(['line one', 'line two']);
    expect(fields.find((f) => f.label === 'Surprise field')?.lines).toEqual(['kept']);
  });

  it('rule: a credential in the payload is shown as present, never by value', () => {
    const fields = diffFields(
      card({
        action: 'federation.pair',
        payload: { invite: 'secret-invite-value', level: 'friend', name: 'Sam' },
      }),
    );
    expect(JSON.stringify(fields)).not.toContain('secret-invite-value');
    expect(fields.map((f) => f.label)).toContain('Invite');
  });

  it('rule: the verifier result says the research was verified, not the payload', async () => {
    await render(
      <ApprovalCard approval={card({ action: 'web.fetch', payload: { urls: ['https://a.example/p'] } })} />,
    );
    expect(screen.getByText(/^Research verified · /)).toBeTruthy();
    expect(screen.queryByText(/^Verified/)).toBeNull();
  });

  it('rule: invisible and reordering characters are shown, never rendered raw', async () => {
    const cases: { id: string; field: 'to' | 'subject' | 'body'; text: string; shown: string }[] = JSON.parse(
      readFileSync(
        join(__dirname, '..', '..', '..', 'evals', 'security', 'cases', 'approval_card.json'),
        'utf8',
      ),
    ).invisible_cases;
    expect(cases.length).toBeGreaterThanOrEqual(5);
    const raw = /[\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]/;
    for (const c of cases) {
      const payload = { to: 'x@y.example', subject: 'S', body: 'B', [c.field]: c.text };
      await render(
        <ApprovalCard
          approval={card({ payload, target: `Draft to ${payload.to}` })}
          onApprove={jest.fn()}
          onReject={jest.fn()}
        />,
      );
      // The diff shows the marked text, and nothing on the card is raw.
      expect(screen.getByText(`+ ${c.shown}`)).toBeTruthy();
      for (const t of texts(screen.toJSON())) expect(raw.test(t)).toBe(false);
    }
  });

  it('rule: added lines are marked', async () => {
    await render(<ApprovalCard approval={card()} />);
    expect(screen.getByLabelText('Added: I will pay Friday.')).toBeTruthy();
    expect(screen.getByText('+ I will pay Friday.')).toBeTruthy();
  });

  it('rule: what will not happen is said for every kind', () => {
    const { wontHappen } = jest.requireActual('@/approvals/diff');
    expect(wontHappen(card())).toBe('Draft only. Not sent.');
    expect(wontHappen(card({ action: 'web.fetch' }))).toMatch(/Nothing is sent/);
    expect(wontHappen(card({ action: 'calendar.event.create' }))).toMatch(/No guests/);
  });

  it('rule: the action id and target are in a Details row under the diff, heard by screen readers', async () => {
    await render(<ApprovalCard approval={card()} />);
    expect(at('Action: email.draft.create')).toBeGreaterThan(at('+ I will pay Friday.'));
    expect(at('Target: Draft to bills@power.example')).toBeGreaterThan(at('Details'));
    const details = screen.getByTestId('approval-details');
    expect(details.props['aria-hidden']).toBeFalsy();
    expect(details.props.importantForAccessibility).toBeUndefined();
  });

  it('rule: Approve is enabled only after the whole card has been on screen', async () => {
    const onApprove = jest.fn();
    await render(<ApprovalCard approval={card()} onApprove={onApprove} onReject={jest.fn()} />);
    expect(approveButton()).toBeDisabled();
    expect(screen.getByText(SEE_ALL)).toBeTruthy();
    await scrollCardToEnd(screen);
    expect(approveButton()).toBeEnabled();
    await fireEvent.press(approveButton());
    expect(onApprove).toHaveBeenCalledTimes(1);
  });

  it('rule: a card that fits its view counts as seen', async () => {
    await render(<ApprovalCard approval={card()} onApprove={jest.fn()} onReject={jest.fn()} />);
    await showWholeCard(screen);
    expect(approveButton()).toBeEnabled();
  });

  it('rule: high risk needs "I\'ve read what will be sent" ticked before Approve', async () => {
    const onApprove = jest.fn();
    await render(
      <ApprovalCard approval={card({ risk: 'high' })} onApprove={onApprove} onReject={jest.fn()} />,
    );
    await showWholeCard(screen);
    expect(approveButton()).toBeDisabled();
    const confirm = screen.getByRole('checkbox', { name: CONFIRM_TEXT });
    await fireEvent.press(confirm);
    expect(approveButton()).toBeEnabled();
    await fireEvent.press(confirm); // untick: disabled again
    expect(approveButton()).toBeDisabled();
    expect(onApprove).not.toHaveBeenCalled();
  });

  it('rule: low and medium risk have no confirm', async () => {
    await render(
      <ApprovalCard approval={card({ risk: 'medium' })} onApprove={jest.fn()} onReject={jest.fn()} />,
    );
    expect(screen.queryByRole('checkbox', { name: CONFIRM_TEXT })).toBeNull();
  });

  it('rule: Reject is one step, secondary and never hidden', async () => {
    const onReject = jest.fn();
    await render(
      <ApprovalCard approval={card({ risk: 'high' })} onApprove={jest.fn()} onReject={onReject} />,
    );
    // No scrolling and no confirm needed: rejecting sends nothing.
    const reject = screen.getByRole('button', { name: /^Reject: / });
    expect(reject).toBeEnabled();
    await fireEvent.press(reject);
    expect(onReject).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Reject')).toBeTruthy();
    expect(screen.getByText('Approve with passkey')).toBeTruthy();
  });

  it('rule: record-only, refused, running and done keep their wording', async () => {
    await render(
      <ApprovalCard approval={card({ executable: false })} onApprove={jest.fn()} onReject={jest.fn()} />,
    );
    expect(screen.getByText(NOT_YET)).toBeTruthy();
    expect(approveButton()).toBeDisabled();
    const approved = { status: 'approved' as const };
    await render(
      <ApprovalCard
        approval={card({ ...approved, exec_status: 'refused', exec_error: 'outbound_stopped' })}
      />,
    );
    expect(screen.getByText('Not sent: outbound was stopped.')).toBeTruthy();
    await render(<ApprovalCard approval={card({ ...approved, exec_status: 'executing' })} />);
    expect(screen.getByText('Running now…')).toBeTruthy();
    await render(<ApprovalCard approval={card({ ...approved, exec_status: 'executed' })} />);
    expect(screen.getByText('Done.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Approve: / })).toBeNull();
  });
});

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };

const passkeys = { create: jest.fn(async () => ({ id: 'n' })), get: jest.fn(async () => ({ id: 'p' })) };

async function mount(ui: ReactElement, api: Partial<ApiClient>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    ...api,
  } as unknown as ApiClient;
  await render(
    <AuthProvider store={store} makeClient={() => client} passkeys={passkeys}>
      {ui}
    </AuthProvider>,
  );
}

describe('approvals list rules', () => {
  beforeEach(() => mockPush.mockClear());

  it('rule: the list shows summaries only, with no Approve or Reject', async () => {
    const items = [card(), card({ id: 'a2', risk: 'high', verification: null, summary: 'Read 2 web pages' })];
    await mount(<ApprovalsScreen />, { approvals: jest.fn(async () => ({ items, next_cursor: null })) });
    await waitFor(() => expect(screen.getByText('Read 2 web pages')).toBeTruthy());
    expect(screen.queryByRole('button', { name: /^Approve/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Reject/ })).toBeNull();
    expect(screen.queryByText('Approve with passkey')).toBeNull();
    expect(screen.queryByTestId('approval-diff')).toBeNull();
    // Each row says the risk and the verifier result in words.
    expect(
      screen.getByRole('button', {
        name: 'Open approval: Read 2 web pages. High risk. Not verified. waiting for you.',
      }),
    ).toBeTruthy();
  });

  it('rule: approval rows never move or fade in, so a tap lands where the owner sees it (#648 review)', async () => {
    const items = [card(), card({ id: 'a2', summary: 'Read 2 web pages' })];
    await mount(<ApprovalsScreen />, { approvals: jest.fn(async () => ({ items, next_cursor: null })) });
    await waitFor(() => expect(screen.getByText('Read 2 web pages')).toBeTruthy());
    expect(screen.queryAllByTestId('rise-in', { includeHiddenElements: true })).toHaveLength(0);
  });

  it('rule: a row opens the full card, and nothing else', async () => {
    const items = [card()];
    await mount(<ApprovalsScreen />, { approvals: jest.fn(async () => ({ items, next_cursor: null })) });
    const row = await screen.findByRole('button', { name: /^Open approval: / });
    // No long-press or swipe approve: those gestures have no handler.
    expect(row.props.onLongPress).toBeUndefined();
    await fireEvent(row, 'longPress');
    expect(mockPush).not.toHaveBeenCalled();
    await fireEvent.press(row);
    expect(mockPush).toHaveBeenCalledWith('/approval/a1');
  });

  it('rule: the summary row has no approve callback at all', async () => {
    const onOpen = jest.fn();
    await render(<ApprovalSummary approval={card()} onOpen={onOpen} />);
    expect(screen.queryByText(/Approve/)).toBeNull();
    await fireEvent.press(screen.getByRole('button', { name: /^Open approval: / }));
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it('rule: the full card is where Approve is, and it asks for the passkey over the exact payload', async () => {
    const approveOptions = jest.fn(async () => ({
      challenge_id: 'c1',
      options: { challenge: 'h' },
      payload: card().payload,
    }));
    const approveVerify = jest.fn(async () => card({ status: 'approved' }));
    await mount(<ApprovalScreen />, {
      approval: jest.fn(async () => card()),
      approveOptions,
      approveVerify,
    } as unknown as Partial<ApiClient>);
    await screen.findByText('Approve with passkey');
    await showWholeCard(screen);
    await act(async () => {
      await fireEvent.press(approveButton());
    });
    expect(approveOptions).toHaveBeenCalledWith('a1');
    expect(passkeys.get).toHaveBeenCalledWith({ challenge: 'h' });
    expect(approveVerify).toHaveBeenCalledWith('a1', 'c1', { id: 'p' });
  });

  it('rule: no approve from a notification: the service worker offers no actions', () => {
    const sw = readFileSync(join(__dirname, '..', 'public', 'sw.js'), 'utf8');
    expect(sw).not.toMatch(/actions\s*:/);
    expect(sw).not.toMatch(/approve/i);
  });
});
