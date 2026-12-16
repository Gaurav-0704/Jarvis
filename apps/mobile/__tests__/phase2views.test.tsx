import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import type { ReactElement } from 'react';

import type {
  ApiClient,
  Commitment,
  EvalRate,
  EvalRun,
  EvalTier,
  HeldItem,
  Me,
  Message,
  PersonCard,
  UserSettings,
  Verification,
} from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { readBubble, splitBudget, Thread } from '@/chat/Thread';
import { REPLY_NOT_VERIFIED } from '@/chat/taskProgress';
import { DID_NOT_PASS, NOT_CHECKED, verificationLabel, verificationTone } from '@/chat/VerificationBadge';
import { notifyRemoved } from '@/removed';
import { actionError, CHANGED, errorText, PASSKEY_CANCELLED, REMOVED } from '@/usePaged';
import InboxScreen from '../app/(tabs)/inbox';
import { routeFor, sourceLabel } from '@/sources';
import { money, TimeZoneSetting } from '@/spend/SpendAndZone';
import { HeldItems } from '@/tasks/HeldItems';
import { rateLine, VerifierEval } from '@/verifier/VerifierEval';

import { ApiError } from '@/api/client';
import CommitmentsScreen, { dueValue, promiseLine } from '../app/(tabs)/commitments';
import PeopleScreen from '../app/(tabs)/people';
import PersonScreen, { DELETE_CONFIRM, FORGET_CONFIRM } from '../app/person/[id]';

const mockPush = jest.fn();
const mockBack = jest.fn();
const mockReplace = jest.fn();
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush, back: mockBack, replace: mockReplace, canGoBack: () => true }),
  useLocalSearchParams: () => ({ id: 'p1' }),
  Stack: { Screen: () => null },
}));

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd' };

async function mount(ui: ReactElement, api: Partial<Record<keyof ApiClient, jest.Mock>>) {
  const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
  const client = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    ...api,
  } as unknown as ApiClient;
  await render(
    <AuthProvider store={store} makeClient={() => client}>
      {ui}
    </AuthProvider>,
  );
}

async function press(label: string) {
  await act(async () => {
    fireEvent.press(screen.getByLabelText(label));
  });
}

beforeEach(() => {
  mockPush.mockClear();
  mockBack.mockClear();
});

const VERIFIED: Verification = {
  stakes: 'routine',
  passed: true,
  confidence: 'high',
  levels: ['L0', 'L1', 'L2', 'L3'].map((level) => ({ level, passed: true, problems: [], flags: [] })),
  claims: [
    {
      ref: 'I1',
      sources: [{ ref: 'message:m1', kind: 'message', link: '/task/t1#message-m1', created_at: null }],
    },
    {
      ref: 'I2',
      sources: [{ ref: 'message:gone', kind: null, link: null, created_at: null }],
    },
  ],
};

const commitment = (over: Partial<Commitment> = {}): Commitment => ({
  id: 'c1',
  who: 'Sam',
  what: 'Return the drill',
  due: '2026-11-28',
  direction: 'by_me',
  status: 'suggested',
  source_ref: 'message:m1',
  source: { ref: 'message:m1', kind: 'message', link: '/chat#message-m1', created_at: null },
  possible_duplicate_of: null,
  person_id: 'p1',
  task_id: null,
  created_at: '2026-11-25T10:00:00Z',
  completed_at: null,
  ...over,
});

describe('sources and verification', () => {
  it('maps source links onto app routes', () => {
    expect(routeFor('/chat#message-1')).toEqual({ pathname: '/chat' });
    expect(routeFor('/task/t1#message-1')).toEqual({ pathname: '/task/[id]', params: { id: 't1' } });
    expect(routeFor('/commitments/c1')).toEqual({ pathname: '/tasks', params: { show: 'commitments' } });
    expect(routeFor('/people/p1#fact-f1')).toEqual({ pathname: '/person/[id]', params: { id: 'p1' } });
    expect(routeFor(null)).toBeNull();
    expect(routeFor('/elsewhere')).toBeNull();
    // A web page the owner approved (ADR 0029): the task, labelled as the site's words.
    expect(routeFor('/task/t1#web-w1')).toEqual({ pathname: '/task/[id]', params: { id: 't1' } });
    expect(routeFor('/approvals#web-w1')).toEqual({ pathname: '/approvals' });
    expect(sourceLabel('web')).toBe("Web page (the site's words)");
    // The owner's own records as sources (#619, #618).
    expect(routeFor('/people/p1')).toEqual({ pathname: '/person/[id]', params: { id: 'p1' } });
    expect(routeFor('/calendar#event-e1')).toEqual({ pathname: '/calendar' });
    expect(sourceLabel('person')).toBe('Person card');
    expect(sourceLabel('task')).toBe('Task');
    expect(sourceLabel('event')).toBe("Assistant's calendar");
  });

  it('labels a result by its levels and confidence', () => {
    expect(verificationLabel(VERIFIED)).toBe('Verified (L0, L1, L2, L3), high confidence');
    expect(verificationLabel({ ...VERIFIED, passed: false })).toBe(DID_NOT_PASS);
    // #621: a reply the verifier never ran on is "Not checked", neutral, not red.
    expect(verificationLabel(null)).toBe(NOT_CHECKED);
    expect(verificationLabel({ ...VERIFIED, passed: false, levels: [] })).toBe(NOT_CHECKED);
    expect(verificationTone(null)).toBe('neutral');
    expect(verificationTone({ ...VERIFIED, passed: false, levels: [] })).toBe('neutral');
    expect(verificationTone({ ...VERIFIED, passed: false })).toBe('danger');
    expect(verificationTone(VERIFIED)).toBe('ok');
  });

  it('shows the badge, the sources and the task a message started', async () => {
    const messages: Message[] = [
      {
        id: 'a1',
        task_id: null,
        role: 'assistant',
        body: 'Here is your reminder.',
        created_at: '2026-11-25T10:01:00Z',
        verification: VERIFIED,
      },
      {
        id: 'u1',
        task_id: null,
        role: 'user',
        body: 'remind me about the drill',
        created_at: '2026-11-25T10:00:00Z',
        started_task: 't9',
      },
    ];
    await mount(
      <Thread
        threadKey="main"
        load={async () => ({ items: messages, next_cursor: null })}
        send={async () => ({ messages: [] })}
        emptyTitle="Empty"
      />,
      {},
    );
    await waitFor(() => expect(screen.getByText('Here is your reminder.')).toBeTruthy());
    expect(screen.getByText('Verified (L0, L1, L2, L3), high confidence')).toBeTruthy();
    await press('Show sources (2)');
    // The sources open in a sheet (Phase 12 slice 4).
    expect(screen.getByText('Source unavailable')).toBeTruthy(); // not a link
    expect(screen.queryByLabelText('Open source: Source unavailable')).toBeNull();
    await press('Open source: Your message');
    expect(mockPush).toHaveBeenCalledWith({ pathname: '/task/[id]', params: { id: 't1' } });
    // Opening a source closes the sheet, so it doesn't cover the source.
    expect(screen.queryByText('Source unavailable')).toBeNull();
    await press('Open the task this started');
    expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/task/[id]', params: { id: 't9' } });
  });
});

describe('Commitments', () => {
  it('describes who promised whom', () => {
    expect(promiseLine(commitment())).toBe('You promised Sam');
    expect(promiseLine(commitment({ direction: 'to_me' }))).toBe('Sam promised you');
    expect(promiseLine(commitment({ who: '' }))).toBe('You promised someone (forgotten)');
  });

  it('accepts, edits and dismisses suggestions', async () => {
    const commitments = jest.fn(async () => ({
      items: [commitment(), commitment({ id: 'c2', what: 'Lend the ladder', possible_duplicate_of: 'c1' })],
      next_cursor: null,
    }));
    const moveCommitment = jest.fn(async () => commitment({ status: 'open' }));
    const editCommitment = jest.fn(async (_id: string, patch: { what: string }) =>
      commitment({ what: patch.what }),
    );
    await mount(<CommitmentsScreen />, { commitments, moveCommitment, editCommitment });
    await waitFor(() => expect(screen.getByText('Return the drill')).toBeTruthy());
    expect(commitments).toHaveBeenCalledWith({ status: 'suggested', cursor: null });
    expect(screen.getByText('possible duplicate')).toBeTruthy();

    await act(async () => {
      fireEvent.press(screen.getAllByLabelText('Accept')[1]!);
    });
    expect(moveCommitment).toHaveBeenCalledWith('c2', 'accept');
    expect(screen.queryByText('Lend the ladder')).toBeNull();

    await press('Edit');
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('What was promised'), 'Return the cordless drill');
    });
    await press('Save');
    expect(editCommitment).toHaveBeenCalledWith('c1', { what: 'Return the cordless drill', who: 'Sam' });
    expect(screen.getByText('Return the cordless drill')).toBeTruthy();

    await press('Dismiss');
    expect(moveCommitment).toHaveBeenLastCalledWith('c1', 'dismiss');
  });

  // #366: the due date can be edited, and a done commitment reopened.
  it('reads a typed due date', () => {
    expect(dueValue('')).toBeNull();
    expect(dueValue(' 2026-12-31 ')).toBe('2026-12-31');
    expect(dueValue('2026-02-30')).toBeUndefined(); // not a real day
    expect(dueValue('31/12/2026')).toBeUndefined();
    // A past date is kept on purpose: it records something already late.
    expect(dueValue('2020-01-15')).toBe('2020-01-15');
    // Years outside 1900-2200 are typos, caught here rather than as a 422.
    expect(dueValue('0000-01-01')).toBeUndefined();
    expect(dueValue('9999-12-31')).toBeUndefined();
    expect(dueValue('1900-01-01')).toBe('1900-01-01');
    expect(dueValue('2200-12-31')).toBe('2200-12-31');
  });

  it('stays in edit mode, keeping the edits, when a save fails', async () => {
    const editCommitment = jest.fn(async () => Promise.reject(new ApiError(500, 'boom')));
    await mount(<CommitmentsScreen />, {
      commitments: jest.fn(async () => ({ items: [commitment()], next_cursor: null })),
      editCommitment,
    });
    await waitFor(() => expect(screen.getByText('Return the drill')).toBeTruthy());
    await press('Edit');
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Due date'), '2020-01-15'); // in the past
    });
    await press('Save');
    expect(editCommitment).toHaveBeenCalledWith('c1', {
      what: 'Return the drill',
      who: 'Sam',
      due: '2020-01-15',
    });
    expect(screen.getByLabelText('Due date').props.value).toBe('2020-01-15');
    expect(screen.getByRole('alert')).toHaveTextContent(/Couldn.t save/);
  });

  it('edits, clears and checks the due date', async () => {
    const editCommitment = jest.fn(async (_id: string, patch: { due?: string | null }) =>
      commitment({ due: patch.due ?? null }),
    );
    await mount(<CommitmentsScreen />, {
      commitments: jest.fn(async () => ({ items: [commitment()], next_cursor: null })),
      editCommitment,
    });
    await waitFor(() => expect(screen.getByText('Return the drill')).toBeTruthy());
    await press('Edit');
    expect(screen.getByLabelText('Due date').props.value).toBe('2026-11-28');
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Due date'), '2026-13-01');
    });
    expect(screen.getByRole('alert')).toHaveTextContent(/Use a date like/);
    expect(screen.getByLabelText('Save')).toBeDisabled();
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Due date'), '2026-12-05');
    });
    await press('Save');
    expect(editCommitment).toHaveBeenLastCalledWith('c1', {
      what: 'Return the drill',
      who: 'Sam',
      due: '2026-12-05',
    });
    expect(screen.getByText('You promised Sam, due 2026-12-05')).toBeTruthy();

    await press('Edit');
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Due date'), '');
    });
    await press('Save');
    expect(editCommitment).toHaveBeenLastCalledWith('c1', {
      what: 'Return the drill',
      who: 'Sam',
      due: null,
    });
    expect(screen.getByText('You promised Sam')).toBeTruthy();
  });

  it('reopens a done commitment', async () => {
    const commitments = jest.fn(async ({ status }: { status: string }) => ({
      items: status === 'done' ? [commitment({ status: 'done', completed_at: '2026-12-01T00:00:00Z' })] : [],
      next_cursor: null,
    }));
    const moveCommitment = jest.fn(async () => commitment({ status: 'open' }));
    await mount(<CommitmentsScreen />, { commitments, moveCommitment });
    await act(async () => {
      fireEvent.press(screen.getByRole('tab', { name: 'Done' }));
    });
    await waitFor(() => expect(screen.getByText('Return the drill')).toBeTruthy());
    expect(screen.queryByLabelText('Edit')).toBeNull();
    await press('Reopen');
    expect(moveCommitment).toHaveBeenCalledWith('c1', 'reopen');
    expect(screen.queryByText('Return the drill')).toBeNull(); // no longer done
  });
});

describe('People', () => {
  it('lists people and adds one', async () => {
    const people = jest.fn(async () => ({
      items: [{ id: 'p1', name: 'Maya', status: 'suggested' as const, created_at: '' }],
      next_cursor: null,
    }));
    const addPerson = jest.fn(async (name: string) => ({
      id: 'p2',
      name,
      status: 'known' as const,
      created_at: '',
    }));
    await mount(<PeopleScreen />, { people, addPerson });
    await waitFor(() => expect(screen.getByText('Maya')).toBeTruthy());
    expect(screen.getByText('suggested')).toBeTruthy();
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Add a person'), ' Sam ');
    });
    await press('Add');
    expect(addPerson).toHaveBeenCalledWith('Sam');
    expect(screen.getByText('Sam')).toBeTruthy();
    await press('Person: Maya');
    expect(mockPush).toHaveBeenCalledWith({ pathname: '/person/[id]', params: { id: 'p1' } });
  });

  it('shows the card, accepts a fact and forgets the person', async () => {
    const card: PersonCard = {
      person: { id: 'p1', name: 'Maya', status: 'known', created_at: '' },
      facts: [
        {
          id: 'f1',
          person_id: 'p1',
          kind: 'date',
          text: 'Birthday',
          month: 3,
          day: 3,
          year: null,
          status: 'suggested',
          source: null,
          possible_duplicate_of: null,
        },
      ],
      commitments: [commitment({ status: 'open', who: 'Maya', what: 'Buy the gift' })],
    };
    const personCard = jest.fn(async () => card);
    const moveFact = jest.fn(async () => ({}));
    const forgetPerson = jest.fn(async () => ({
      facts_deleted: 1,
      commitments_blanked: 1,
      held_dismissed: 0,
      scopes_updated: 0,
    }));
    await mount(<PersonScreen />, { personCard, moveFact, forgetPerson });
    await waitFor(() => expect(screen.getByText('Birthday on 03-03')).toBeTruthy());
    expect(screen.getByText('Buy the gift')).toBeTruthy();
    await press('Accept fact');
    expect(moveFact).toHaveBeenCalledWith('f1', 'accept');
    // Nothing is deleted until the owner says yes (#627).
    await press('Forget this person');
    expect(forgetPerson).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent(FORGET_CONFIRM);
    await press('Keep');
    expect(screen.queryByText(FORGET_CONFIRM)).toBeNull();
    await press('Forget this person');
    await press('Yes, forget');
    expect(forgetPerson).toHaveBeenCalledWith('p1');
    expect(mockBack).toHaveBeenCalled();
  });

  it('Delete card asks first and says what goes (#627)', async () => {
    const deletePerson = jest.fn(async () => undefined);
    await mount(<PersonScreen />, {
      personCard: jest.fn(async () => ({
        person: { id: 'p1', name: 'Maya', status: 'known', created_at: '' },
        facts: [],
        commitments: [],
      })),
      deletePerson,
    });
    await waitFor(() => expect(screen.getByLabelText('Delete card')).toBeTruthy());
    await press('Delete card');
    expect(screen.getByRole('alert')).toHaveTextContent(DELETE_CONFIRM);
    expect(deletePerson).not.toHaveBeenCalled();
    await press('Yes, delete');
    expect(deletePerson).toHaveBeenCalledWith('p1');
  });

  it('a removed person says so, with a way back, not an error code (#627)', async () => {
    await mount(<PersonScreen />, {
      personCard: jest.fn(async () => Promise.reject(new ApiError(404, 'not_found'))),
    });
    expect(await screen.findByText('This person was removed')).toBeTruthy();
    expect(screen.queryByText(/\(404\)/)).toBeNull();
    await press('Back to People');
    expect(mockReplace).toHaveBeenCalledWith(expect.stringMatching(/\/people$/));
  });

  it('the People list drops a person removed on their page (#627)', async () => {
    const people = jest.fn(async () => ({
      items: [
        { id: 'p1', name: 'Maya', status: 'known', created_at: '' },
        { id: 'p2', name: 'Sam', status: 'known', created_at: '' },
      ],
      next_cursor: null,
    }));
    await mount(<PeopleScreen />, { people });
    await waitFor(() => expect(screen.getByText('Maya')).toBeTruthy());
    await act(async () => notifyRemoved('person', 'p1'));
    expect(screen.queryByText('Maya')).toBeNull();
    expect(screen.getByText('Sam')).toBeTruthy();
  });
});

describe('Held-back items', () => {
  const held = (over: Partial<HeldItem> = {}): HeldItem => ({
    id: 'h1',
    task_id: 't1',
    kind: 'commitment',
    reason: 'kind_not_in_scope',
    status: 'held',
    text: 'Pay for the gift',
    who: 'Maya',
    due: '',
    sources: [],
    ...over,
  });

  it('lists what was held back and adds it only when asked', async () => {
    const heldItems = jest
      .fn()
      .mockResolvedValueOnce([held()])
      .mockResolvedValueOnce([held({ status: 'released' })]);
    const decideHeld = jest.fn(async () => ({}));
    await mount(<HeldItems taskId="t1" />, { heldItems, decideHeld });
    await waitFor(() => expect(screen.getByText('Held back (1)')).toBeTruthy());
    expect(screen.getByText('Pay for the gift (Maya)')).toBeTruthy();
    expect(decideHeld).not.toHaveBeenCalled(); // nothing on its own
    await press('Add it anyway: Pay for the gift');
    expect(decideHeld).toHaveBeenCalledWith('h1', 'release');
    await waitFor(() => expect(screen.queryByText('Held back (1)')).toBeNull());
  });

  it('shows nothing when nothing was held back', async () => {
    await mount(<HeldItems taskId="t1" />, {
      heldItems: jest.fn(async () => [held({ status: 'dismissed' })]),
    });
    await act(async () => {});
    expect(screen.queryByText(/Held back/)).toBeNull();
  });
});

describe('Settings additions', () => {
  it('formats spend', () => {
    expect(money('0.4', '5')).toBe('$0.40 of $5.00');
  });

  it('saves a time zone and explains an unknown one', async () => {
    const settings: UserSettings = {
      assistant_name: 'Friday',
      kill_switch: false,
      time_zone: 'America/New_York',
    };
    const onSaved = jest.fn();
    const updateTimeZone = jest
      .fn()
      .mockResolvedValueOnce({ ...settings, time_zone: 'Europe/London' })
      .mockRejectedValueOnce(new (jest.requireActual('@/api/client').ApiError)(422, 'bad'));
    await mount(<TimeZoneSetting settings={settings} onSaved={onSaved} />, { updateTimeZone });
    const button = screen.getByLabelText('Save time zone');
    expect(button).toBeDisabled(); // unchanged
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Time zone'), 'Europe/London');
    });
    await press('Save time zone');
    expect(updateTimeZone).toHaveBeenCalledWith('Europe/London');
    expect(onSaved).toHaveBeenCalledWith({ ...settings, time_zone: 'Europe/London' });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Time zone'), 'Mars/Base');
    });
    await press('Save time zone');
    expect(screen.getByRole('alert')).toHaveTextContent(/isn’t a known time zone/);
  });
});

describe('Verifier eval', () => {
  const rate = (hits: number, n: number, lo: number, hi: number): EvalRate => ({
    hits,
    n,
    rate: n ? hits / n : null,
    ci95: n ? [lo, hi] : null,
  });
  const tier = (model: string): EvalTier => ({
    role: 'verifier',
    model,
    results: 30,
    failed_calls: [],
    catch: rate(18, 20, 0.699, 0.9721),
    catch_by_error: { wrong_date: rate(4, 4, 0.5101, 1), scope_creep: rate(2, 4, 0.15, 0.85) },
    false_alarm: rate(1, 15, 0.0119, 0.2982),
    cost_usd: '0.31',
    cost_per_result_usd: '0.0103',
  });
  const done: EvalRun = {
    id: 'r1',
    status: 'done',
    created_at: '',
    started_at: '',
    finished_at: '',
    fixtures_version: 1,
    estimate_usd: '2.40',
    cost_usd: '0.95',
    failure: null,
    report: { fixtures_version: 1, tiers: { routine: tier('sonnet'), high: tier('opus') } },
  };

  it('formats a rate with its 95% interval', () => {
    expect(rateLine(rate(18, 20, 0.699, 0.9721))).toBe('18/20 (90%, 95% CI 70–97%)');
    expect(rateLine(rate(0, 0, 0, 0))).toBe('none');
  });

  it('shows the latest report and explains a refusal', async () => {
    const latestVerifierEval = jest.fn(async () => done);
    const startVerifierEval = jest
      .fn()
      .mockRejectedValueOnce(new (jest.requireActual('@/api/client').ApiError)(403, 'staging_only'));
    await mount(<VerifierEval />, { latestVerifierEval, startVerifierEval });
    await waitFor(() => expect(screen.getByText('Routine verifier (sonnet)')).toBeTruthy());
    expect(screen.getAllByText('Caught: 18/20 (90%, 95% CI 70–97%)')).toHaveLength(2);
    expect(screen.getAllByText('False alarms: 1/15 (7%, 95% CI 1–30%)')).toHaveLength(2);
    expect(screen.getAllByText('Scope creep: 2/4 (50%, 95% CI 15–85%)')).toHaveLength(2);
    await press('Run verifier eval');
    expect(startVerifierEval).toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent('The verifier eval runs on staging only.');
  });
});

describe('the budget line (#628)', () => {
  it('splits the code-written last line off the answer', () => {
    expect(splitBudget('Here is the plan.\n\nModel budget: up to $0.77 of $4.58 left today.')).toEqual({
      text: 'Here is the plan.',
      budget: 'Model budget: up to $0.77 of $4.58 left today.',
    });
    expect(splitBudget('No line here.')).toEqual({ text: 'No line here.', budget: null });
    // Only a last line counts: the same words mid-answer stay in the answer.
    const mid = 'Model budget: quoted\nmore text';
    expect(splitBudget(`a\n${mid}`)).toEqual({ text: `a\n${mid}`, budget: null });
  });
});

describe('the task thread shows CEO replies without code\u2019s raw markers (#621)', () => {
  const BUDGET = 'Model budget: up to $0.77 of $4.58 left today.';
  const at = (id: string, body: string, over: Partial<Message> = {}): Message => ({
    id,
    task_id: 't1',
    role: 'assistant',
    body,
    created_at: `2026-12-16T10:0${id.length}:00Z`,
    ...over,
  });

  // What both CEOs now post (personal.py, business.py): the reply, code's
  // marker, then the budget line last.
  const SELF = 'Model budget: nothing more for this reply ($4.58 left today).';
  const handOff = at('h', `I've asked Life Admin.\n\n${REPLY_NOT_VERIFIED}\n${BUDGET}`);
  const selfAnswer = at('s', `Your next bill is Dec 20.\n\n${REPLY_NOT_VERIFIED}\n${SELF}`);
  const deptAnswer = at('d', 'Electricity is due Dec 20.');

  it('takes the budget line off first, then the not-verified marker', () => {
    expect(readBubble(handOff)).toEqual({ text: "I've asked Life Admin.", budget: BUDGET, unchecked: false });
    expect(readBubble(selfAnswer)).toEqual({
      text: 'Your next bill is Dec 20.',
      budget: SELF,
      unchecked: true,
    });
    // A checked message and a user message are left as they are.
    const checked = at('c', `Suggestions:\n- Pay it\n${BUDGET}`, { verification: VERIFIED });
    expect(readBubble(checked, true)).toEqual({ text: checked.body, budget: null, unchecked: false });
    expect(readBubble({ ...at('u', `Hi\n${BUDGET}`), role: 'user' }, true).budget).toBeNull();
  });

  it('matches the task card: a plan hand-off has no chip, every other unchecked reply in a task has one', () => {
    expect(readBubble(handOff, true).unchecked).toBe(false);
    expect(readBubble(selfAnswer, true).unchecked).toBe(true);
    expect(readBubble(deptAnswer, true).unchecked).toBe(true);
    // The main chat marks only what code marked: router acknowledgements stay plain.
    expect(readBubble(at('r', 'On it.')).unchecked).toBe(false);
    expect(readBubble(selfAnswer).unchecked).toBe(true);
  });

  it('renders a task thread without raw markers, with a chip on each answer and a clean label', async () => {
    await mount(
      <Thread
        threadKey="task:t1"
        load={async () => ({ items: [deptAnswer, selfAnswer, handOff], next_cursor: null })}
        send={async () => ({ messages: [] })}
        emptyTitle="Empty"
        taskThread
      />,
      {},
    );
    await waitFor(() => expect(screen.getByText('Your next bill is Dec 20.')).toBeTruthy());
    expect(screen.getByText("I've asked Life Admin.")).toBeTruthy();
    expect(screen.queryByText(new RegExp(REPLY_NOT_VERIFIED.replace(/[().]/g, '\\$&')))).toBeNull();
    // The two answers have a chip; the hand-off (the plan) has none.
    expect(screen.getAllByText(NOT_CHECKED)).toHaveLength(2);
    expect(screen.getByText(BUDGET)).toBeTruthy();
    expect(screen.getByText(SELF)).toBeTruthy();
    // Screen readers hear the cleaned text, not the marker or the budget line.
    expect(screen.getByLabelText('Assistant: Your next bill is Dec 20.')).toBeTruthy();
    expect(screen.getByLabelText("Assistant: I've asked Life Admin.")).toBeTruthy();
  });

  it('in the main chat a router reply gets no chip', async () => {
    await mount(
      <Thread
        threadKey="main"
        load={async () => ({
          items: [at('r', 'On it: I started a task.', { task_id: null })],
          next_cursor: null,
        })}
        send={async () => ({ messages: [] })}
        emptyTitle="Empty"
      />,
      {},
    );
    await waitFor(() => expect(screen.getByText('On it: I started a task.')).toBeTruthy());
    expect(screen.queryByText(NOT_CHECKED)).toBeNull();
  });
});

describe('action errors say what happened, not a status code (#628)', () => {
  it('removed and already-changed items read plainly', () => {
    expect(actionError(new ApiError(404, 'x'), 'update')).toBe(REMOVED);
    expect(actionError(new ApiError(409, 'x'), 'update')).toBe(CHANGED);
    expect(actionError(new ApiError(500, 'x'), 'update')).toBe("Couldn't update (500). Try again.");
    expect(errorText(new ApiError(404, 'x'))).toBe(REMOVED);
  });
});

describe('#645 review follow-ups', () => {
  it('a cancelled passkey check is said as such, not as a connection problem', () => {
    const cancelled = new Error('The operation either timed out or was not allowed.');
    cancelled.name = 'NotAllowedError';
    expect(actionError(cancelled, 'update')).toBe(PASSKEY_CANCELLED);
    expect(actionError(new TypeError('Failed to fetch'), 'update')).toMatch(/^Couldn't reach the server/);
  });

  it('a 409 on an action says so and reloads the list', async () => {
    let round = 0;
    const commitments = jest.fn(async () => ({
      items: round++ === 0 ? [commitment()] : [commitment({ what: 'Return the drill (edited elsewhere)' })],
      next_cursor: null,
    }));
    const moveCommitment = jest.fn(async () => Promise.reject(new ApiError(409, 'already_moved')));
    await mount(<CommitmentsScreen />, { commitments, moveCommitment });
    await waitFor(() => expect(screen.getByText('Return the drill')).toBeTruthy());
    const before = commitments.mock.calls.length;
    await act(async () => {
      fireEvent.press(screen.getAllByLabelText('Accept')[0]!);
    });
    expect(screen.getByRole('alert')).toHaveTextContent(CHANGED);
    await waitFor(() => expect(commitments.mock.calls.length).toBeGreaterThan(before));
    expect(await screen.findByText('Return the drill (edited elsewhere)')).toBeTruthy();
  });

  it("an empty Inbox offers Connections only when Gmail isn't connected", async () => {
    const emails = jest.fn(async () => ({ items: [], next_cursor: null }));
    await mount(<InboxScreen />, {
      emails,
      googleStatus: jest.fn(async () => ({ connected: true, status: 'active' })),
    });
    expect(await screen.findByText('No emails yet')).toBeTruthy();
    expect(screen.getByText('Recent emails show up here after the next check.')).toBeTruthy();
    expect(screen.queryByLabelText('Open Connections')).toBeNull();
  });

  it("an empty Inbox still offers Connections when the Gmail status can't be read (#648 review)", async () => {
    await mount(<InboxScreen />, {
      emails: jest.fn(async () => ({ items: [], next_cursor: null })),
      googleStatus: jest.fn(async () => Promise.reject(new ApiError(500, 'down'))),
    });
    expect(await screen.findByLabelText('Open Connections')).toBeTruthy();
  });
});
