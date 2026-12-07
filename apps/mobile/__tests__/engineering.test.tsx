import { act, fireEvent, render, screen } from '@testing-library/react-native';
import type { ReactElement } from 'react';

import type { ApiClient, EngineeringItem, Me } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';

import EngineeringScreen, {
  ENGINEERING_NOTE,
  FILE_NOTE,
  NOT_SET_UP,
  OWNER_ONLY_TEXT,
} from '../app/(tabs)/engineering';

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), back: jest.fn() }),
  useLocalSearchParams: () => ({}),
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
  const target = await screen.findByLabelText(label);
  await act(async () => {
    fireEvent.press(target);
  });
}

const item = (over: Partial<EngineeringItem> = {}): EngineeringItem => ({
  id: 'e1',
  task_id: 't1',
  message_id: 'm1',
  kind: 'fix',
  title: 'Reminders lose the due date',
  issue_body: '## Problem\nThe due date is lost.',
  prompt: 'Read CLAUDE.md first.\n<task>Fix it</task>',
  owner_only: false,
  labels: ['fix'],
  status: 'draft',
  created_at: '2026-12-05T10:00:00Z',
  updated_at: '2026-12-05T10:00:00Z',
  ...over,
});

describe('Engineering (Phase 7)', () => {
  it('shows the issue and the prompt, with no file, send or run control', async () => {
    await mount(<EngineeringScreen />, {
      engineeringItems: jest.fn(async () => ({ items: [item()], next_cursor: null })),
      githubStatus: jest.fn(async () => ({ configured: true, repo: 'o/r', can_file: false })),
    });
    expect(await screen.findByText('Reminders lose the due date')).toBeTruthy();
    expect(screen.getByText(ENGINEERING_NOTE)).toBeTruthy();
    await press('Show prompt');
    expect(screen.getByLabelText('Claude Code prompt')).toBeTruthy();
    // Not the instance operator: no filing control (owner decision D1).
    for (const word of [/file on/i, /send/i, /run/i, /execute/i, /github/i, /approve/i]) {
      expect(screen.queryAllByRole('button', { name: word })).toEqual([]);
    }
  });

  // #364: the issue body is Markdown; show it rendered, never as raw markup,
  // with no HTML and no link to follow.
  it('renders the issue body as safe Markdown', async () => {
    const body = [
      '## Fix',
      'The **due date** is lost in `save()`.',
      '',
      '- one step',
      '1. first',
      'See [the docs](https://evil.example/x) <b>now</b>.',
    ].join('\n');
    await mount(<EngineeringScreen />, {
      engineeringItems: jest.fn(async () => ({ items: [item({ issue_body: body })], next_cursor: null })),
      githubStatus: jest.fn(async () => ({ configured: true, repo: 'o/r', can_file: false })),
    });
    expect(await screen.findByRole('header', { name: 'Fix' })).toBeTruthy();
    expect(screen.queryByText(/##/)).toBeNull();
    expect(screen.queryByText(/\*\*/)).toBeNull();
    expect(screen.getByText('• one step')).toBeTruthy();
    expect(screen.getByText('1. first')).toBeTruthy();
    expect(screen.getByText('See the docs now.')).toBeTruthy();
    expect(screen.queryByText(/evil\.example|<b>/)).toBeNull();
    expect(screen.queryAllByRole('link')).toEqual([]);
  });

  it('lets the operator ask to file, which only requests an approval (ADR 0040)', async () => {
    const fileEngineeringItem = jest.fn(async () => ({ approval_id: 'a1' }));
    await mount(<EngineeringScreen />, {
      engineeringItems: jest.fn(async () => ({ items: [item()], next_cursor: null })),
      githubStatus: jest.fn(async () => ({ configured: true, repo: 'o/r', can_file: true })),
      fileEngineeringItem,
    });
    expect(await screen.findByText('GitHub filing: o/r')).toBeTruthy();
    await press('File on GitHub');
    expect(fileEngineeringItem).toHaveBeenCalledWith('e1');
    expect(await screen.findByText(FILE_NOTE)).toBeTruthy();
  });

  it('shows a filed item with its issue and no controls', async () => {
    const engineeringItems = jest.fn(async (_c: unknown, status: string) => ({
      items:
        status === 'filed'
          ? [item({ status: 'filed', issue_number: 12, issue_url: 'https://h/o/r/issues/12' })]
          : [],
      next_cursor: null,
    }));
    await mount(<EngineeringScreen />, {
      engineeringItems,
      githubStatus: jest.fn(async () => ({ configured: false, repo: null, can_file: false })),
    });
    expect(await screen.findByText(NOT_SET_UP)).toBeTruthy();
    await press('Show filed');
    expect(await screen.findByText('Filed as #12 (https://h/o/r/issues/12)')).toBeTruthy();
    expect(screen.queryByLabelText('Discard')).toBeNull();
    expect(screen.queryByLabelText('File on GitHub')).toBeNull();
  });

  it('shows no prompt control for an owner-only item', async () => {
    await mount(<EngineeringScreen />, {
      engineeringItems: jest.fn(async () => ({
        items: [item({ owner_only: true, prompt: null, labels: ['fix', 'owner-only-review'] })],
        next_cursor: null,
      })),
    });
    expect(await screen.findByText(OWNER_ONLY_TEXT)).toBeTruthy();
    expect(screen.getByText('owner-only review')).toBeTruthy();
    expect(screen.queryByLabelText('Show prompt')).toBeNull();
    expect(screen.queryByLabelText('Copy prompt')).toBeNull();
  });

  it('discards an item', async () => {
    const discardEngineeringItem = jest.fn(async () => item({ status: 'discarded' }));
    await mount(<EngineeringScreen />, {
      engineeringItems: jest.fn(async () => ({ items: [item()], next_cursor: null })),
      discardEngineeringItem,
    });
    await press('Discard');
    expect(discardEngineeringItem).not.toHaveBeenCalled(); // asks first
    await press('Yes, discard');
    expect(discardEngineeringItem).toHaveBeenCalledWith('e1');
    expect(screen.queryByText('Reminders lose the due date')).toBeNull();
  });
});
