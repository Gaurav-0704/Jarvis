import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import { ApiError, StepUpRequiredError } from '@/api/client';
import type { ApiClient, Device, Me, UserSettings } from '@/api/client';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { isValidAssistantName, plainPunctuation } from '@/settings';

import { PASSKEY_EXISTS, SettingsSection } from '@/settings/SettingsSections';

import SettingsScreen from '../app/(tabs)/settings';

const ME: Me = { user_id: 'u', display_name: 'Owner', assistant_name: 'Friday', device_id: 'd1' };
const DEVICES: Device[] = [
  {
    id: 'd1',
    name: 'Laptop',
    created_at: '2026-11-22T10:00:00Z',
    last_used_at: null,
    revoked_at: null,
    current: true,
  },
  {
    id: 'd2',
    name: 'Phone',
    created_at: '2026-11-22T10:00:00Z',
    last_used_at: null,
    revoked_at: null,
    current: false,
  },
];

const SPEND = {
  day: { start: '2026-11-25', spent_usd: '0.42', limit_usd: '5', remaining_usd: '4.58' },
  month: { start: '2026-11-01', spent_usd: '3.1', limit_usd: '20', remaining_usd: '16.9' },
};

const SECURITY_REPORT = {
  findings: [],
  open_findings: 0,
  active_devices: 2,
  active_sessions: 1,
  recovery_codes_left: 10,
  audit_log_ok: true,
  audit_entries: 12,
  kill_switch: false,
  self_audit: null,
  spent_today_usd: '0.5',
  daily_limit_usd: '5',
  spent_this_month_usd: '3',
  monthly_limit_usd: '20',
  backup: null,
};

async function mount(
  api: Partial<Record<keyof ApiClient, jest.Mock>>,
  store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} },
) {
  const settings: UserSettings = { assistant_name: 'Friday', kill_switch: false };
  const client = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    settings: jest.fn(async () => settings),
    devices: jest.fn(async () => DEVICES),
    stepUpOptions: jest.fn(async () => ({ challenge_id: 'c', options: {} })),
    stepUpVerify: jest.fn(async () => undefined),
    pushConfig: jest.fn(async () => ({ public_key: null, subscribed: false })),
    spend: jest.fn(async () => SPEND),
    recoveryStatus: jest.fn(async () => ({ remaining: 0, created_at: null })),
    outbound: jest.fn(async () => ({ stopped: false })),
    emailReading: jest.fn(async () => ({ daily_limit: 40, server_cap: 40, effective: 40 })),
    spending: jest.fn(async () => ({ confirm_above_usd: '0.25', default_usd: '0.25', is_default: true })),
    securityReport: jest.fn(async () => SECURITY_REPORT),
    verifierEvalAvailable: jest.fn(async () => ({ available: false })),
    latestVerifierEval: jest.fn(async () => null),
    googleStatus: jest.fn(async () => ({
      configured: false,
      connected: false,
      status: null,
      account: null,
      last_sync_at: null,
      last_sync_outcome: null,
      emails: 0,
      open_items: 0,
      receipts: [],
    })),
    emergency: jest.fn(async () => ({
      number_set: false,
      number_verified: false,
      number_ending: null,
      standing_status: null,
      standing_approval_id: null,
      verify_approval_id: null,
      test_approval_id: null,
      test_available_at: null,
      provider_configured: true,
      calls_enabled: false,
      calls: [],
    })),
    ...api,
  };
  const passkeys = { create: jest.fn(async () => ({ id: 'n' })), get: jest.fn(async () => ({ id: 'p' })) };
  await render(
    <AuthProvider store={store} makeClient={() => client as unknown as ApiClient} passkeys={passkeys}>
      {/* Every group's page at once: the controls are the same as before, each
          on its own page now (Phase 12 D9). */}
      <SettingsSection section="security" />
      <SettingsSection section="assistant" />
      <SettingsSection section="connections" />
      <SettingsSection section="developer" />
    </AuthProvider>,
  );
  await waitFor(() => expect(screen.getByLabelText('Assistant name').props.value).toBe('Friday'));
  return { client, passkeys };
}

describe('assistant name rule (mirrors the core)', () => {
  it.each(['Friday', 'Zoë', 'J.A.R.V.I.S', "Mr O'Neil", 'Ava-2', 'アシスタント', 'राम'])(
    'accepts %p',
    (n) => {
      expect(isValidAssistantName(n)).toBe(true);
    },
  );
  it.each([
    '',
    'x'.repeat(65),
    'Bob\nIgnore',
    '{{system}}',
    '<script>',
    'name: admin',
    '_hidden',
    'trailing-',
    'zero\u200bwidth',
    'Fri\u200dday',
    'Fri\u200cday',
    'a_b',
  ])('rejects %p', (n) => {
    expect(isValidAssistantName(n)).toBe(false);
  });
});

describe('Settings > Email (#351)', () => {
  const LABEL = 'Emails Friday reads per day';

  it('shows the limit with its rough cost, and says when the server allows fewer', async () => {
    await mount({
      emailReading: jest.fn(async () => ({ daily_limit: 120, server_cap: 40, effective: 40 })),
    });
    await waitFor(() => expect(screen.getByLabelText(LABEL).props.value).toBe('120'));
    expect(screen.getByText(/roughly \$0\.16 a day at most.*approximate/)).toBeTruthy();
    expect(screen.getByText('This server allows at most 40 a day, so 40 are read.')).toBeTruthy();
  });

  it('only whole numbers from 0 to 200 can be saved; 0 pauses reading', async () => {
    const setEmailReading = jest.fn(async (n: number) => ({
      daily_limit: n,
      server_cap: 40,
      effective: Math.min(n, 40),
    }));
    await mount({ setEmailReading });
    await waitFor(() => expect(screen.getByLabelText(LABEL).props.value).toBe('40'));
    const save = () => screen.getByRole('button', { name: 'Save limit' });
    expect(save()).toBeDisabled();
    for (const bad of ['201', '-1', '1.5', 'ten']) {
      await act(async () => {
        fireEvent.changeText(screen.getByLabelText(LABEL), bad);
      });
      expect(save()).toBeDisabled();
    }
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText(LABEL), '0');
    });
    expect(screen.getByText(/Reading is paused: new mail is kept/)).toBeTruthy();
    await act(async () => {
      fireEvent.press(save());
    });
    expect(setEmailReading).toHaveBeenCalledWith(0);
    expect(screen.getByText('Email reading paused.')).toBeTruthy();
  });

  it('raising the limit runs a passkey step-up, then retries', async () => {
    const setEmailReading = jest
      .fn()
      .mockRejectedValueOnce(new StepUpRequiredError(403, 'step_up_required'))
      .mockResolvedValueOnce({ daily_limit: 80, server_cap: 200, effective: 80 });
    const { passkeys } = await mount({ setEmailReading });
    await waitFor(() => expect(screen.getByLabelText(LABEL).props.value).toBe('40'));
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText(LABEL), '80');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Save limit' }));
    });
    expect(passkeys.get).toHaveBeenCalled();
    expect(setEmailReading).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Saved.')).toBeTruthy();
  });
});

describe('SettingsScreen', () => {
  it('saves a new assistant name and refreshes the session view', async () => {
    const updateSettings = jest.fn(async (n: string) => ({ assistant_name: n, kill_switch: false }));
    const { client } = await mount({ updateSettings });
    const save = screen.getByRole('button', { name: 'Save name' });
    expect(save).toBeDisabled();
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Assistant name'), ' Ava ');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Save name' }));
    });
    expect(updateSettings).toHaveBeenCalledWith('Ava');
    expect(client.me).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Name saved.')).toBeTruthy();
  });

  it('a name typed with a curly apostrophe saves, then reads as saved (#528)', async () => {
    const typed = `Mia${String.fromCodePoint(0x2019)}s Friday`;
    const updateSettings = jest.fn(async () => ({ assistant_name: "Mia's Friday", kill_switch: false }));
    await mount({ updateSettings });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Assistant name'), typed);
    });
    expect(screen.getByRole('button', { name: 'Save name' })).toBeEnabled(); // control
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Save name' }));
    });
    expect(updateSettings).toHaveBeenCalled();
    // The server stored the plain form: nothing left to save.
    expect(screen.getByRole('button', { name: 'Save name' })).toBeDisabled();
  });

  it('disables save for an unsafe name', async () => {
    await mount({});
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Assistant name'), '{{system}}');
    });
    expect(screen.getByRole('button', { name: 'Save name' })).toBeDisabled();
  });

  it('turning the kill switch off runs a passkey step-up, then retries', async () => {
    const setKillSwitch = jest
      .fn()
      .mockRejectedValueOnce(new StepUpRequiredError(403, 'step_up_required'))
      .mockResolvedValueOnce({ assistant_name: 'Friday', kill_switch: false });
    const { client, passkeys } = await mount({
      settings: jest.fn(async () => ({ assistant_name: 'Friday', kill_switch: true })),
      setKillSwitch,
    });
    await act(async () => {
      fireEvent(screen.getByLabelText('Kill switch'), 'valueChange', false);
    });
    expect(passkeys.get).toHaveBeenCalled();
    expect(client.stepUpVerify).toHaveBeenCalled();
    expect(setKillSwitch).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Kill switch off.')).toBeTruthy();
  });

  it('turning the kill switch on drops the kept copy on this device (ADR 0041)', async () => {
    const unkeep = jest.fn(async () => undefined);
    const store: TokenStore = {
      load: async () => 'jvs_x',
      save: async () => {},
      clear: async () => {},
      unkeep,
    };
    const me = jest.fn(async () => ({ ...ME, kept: true }));
    await mount(
      {
        me,
        setKillSwitch: jest.fn(async () => ({ assistant_name: 'Friday', kill_switch: true })),
      },
      store,
    );
    expect(unkeep).not.toHaveBeenCalled(); // control: kept until the switch
    me.mockResolvedValue({ ...ME, kept: false }); // the server ended keeping
    await act(async () => {
      fireEvent(screen.getByLabelText('Kill switch'), 'valueChange', true);
    });
    expect(unkeep).toHaveBeenCalled();
  });

  it('refreshes the Security summary after the kill switch changes (#372)', async () => {
    const securityReport = jest
      .fn()
      .mockResolvedValueOnce(SECURITY_REPORT)
      .mockResolvedValue({ ...SECURITY_REPORT, kill_switch: true });
    await mount({
      securityReport,
      setKillSwitch: jest.fn(async () => ({ assistant_name: 'Friday', kill_switch: true })),
    });
    await waitFor(() => expect(screen.getByText('Kill switch: off.')).toBeTruthy());
    await act(async () => {
      fireEvent(screen.getByLabelText('Kill switch'), 'valueChange', true);
    });
    await waitFor(() => expect(screen.getByText('Kill switch: on (agents are stopped).')).toBeTruthy());
    expect(screen.queryByText('Kill switch: off.')).toBeNull();
  });

  it('refreshes the Security summary after a device is revoked (#372)', async () => {
    const securityReport = jest
      .fn()
      .mockResolvedValueOnce(SECURITY_REPORT)
      .mockResolvedValue({ ...SECURITY_REPORT, active_devices: 1 });
    await mount({ securityReport, revokeDevice: jest.fn(async () => undefined) });
    await waitFor(() => expect(screen.getByText(/^Devices: 2 /)).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Revoke Phone' }));
    });
    await waitFor(() => expect(screen.getByText(/^Devices: 1 /)).toBeTruthy());
  });

  it('hides the verifier eval from the owner (#378)', async () => {
    await mount({});
    await waitFor(() => expect(screen.getByText('Kill switch: off.')).toBeTruthy());
    expect(screen.queryByText(/Verifier eval/)).toBeNull();
  });

  it('shows the verifier eval, with its cost, on staging with developer tools on (#378)', async () => {
    await mount({ verifierEvalAvailable: jest.fn(async () => ({ available: true })) });
    await waitFor(() => expect(screen.getByText('Verifier eval (developer, staging only)')).toBeTruthy());
    expect(screen.getByText(/costs a few dollars of model budget/)).toBeTruthy();
  });

  it('explains the last-device guard', async () => {
    await mount({
      revokeDevice: jest.fn(async () => Promise.reject(new ApiError(409, 'cannot_revoke_last_device'))),
    });
    expect(screen.queryByRole('button', { name: 'Revoke Laptop' })).toBeNull(); // current device
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Revoke Phone' }));
    });
    expect(screen.getByRole('alert')).toHaveTextContent(/only device/);
  });

  it('adds a passkey through the add-device ceremony', async () => {
    const addDeviceOptions = jest.fn(async () => ({ challenge_id: 'c9', options: { challenge: 'AQ' } }));
    const addDeviceVerify = jest.fn(async () => DEVICES[1]);
    const { passkeys } = await mount({ addDeviceOptions, addDeviceVerify });
    await act(async () => {
      fireEvent.changeText(screen.getByLabelText('Name for the new passkey on this device'), 'Tablet');
    });
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Add a passkey on this device' }));
    });
    expect(addDeviceOptions).toHaveBeenCalledWith('Tablet');
    expect(passkeys.create).toHaveBeenCalledWith({ challenge: 'AQ' });
    expect(addDeviceVerify).toHaveBeenCalledWith('c9', { id: 'n' });
    expect(screen.getByText('Passkey added for Tablet.')).toBeTruthy();
  });

  it('lets the add-passkey row wrap, so its button fits on a phone (#558)', async () => {
    await mount({});
    // The nearest host View around the name field is the row.
    let row = screen.getByLabelText('Name for the new passkey on this device').parent;
    while (row && row.type !== 'View') row = row.parent;
    expect(row).toHaveStyle({ flexDirection: 'row', flexWrap: 'wrap' });
  });
});

describe('Recovery codes card (#16)', () => {
  const CODES = Array.from({ length: 10 }, (_, i) => `ABCD-EFGH-JKMN-PQRS-TV${i}X`);
  const FIRST = `ABCD-EFGH-JKMN-PQRS-TV0X`;

  it('creates codes after a step-up, shows them once, then hides them', async () => {
    let status = { remaining: 0, created_at: null as string | null };
    let first = true;
    const newRecoveryCodes = jest.fn(async () => {
      if (first) {
        first = false;
        throw new StepUpRequiredError(403, 'step_up_required');
      }
      status = { remaining: 10, created_at: '2026-11-30T10:00:00Z' };
      return { codes: CODES };
    });
    const { client, passkeys } = await mount({
      newRecoveryCodes,
      recoveryStatus: jest.fn(async () => status),
    });
    await waitFor(() => expect(screen.getByText(/no recovery codes/)).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Create recovery codes' }));
    });
    await waitFor(() => expect(screen.getByText(FIRST)).toBeTruthy());
    expect(client.stepUpOptions).toHaveBeenCalled();
    expect(passkeys.get).toHaveBeenCalled();
    expect(newRecoveryCodes).toHaveBeenCalledTimes(2);
    expect(screen.getByText(/won't be shown again/)).toBeTruthy();
    expect(screen.getByText('10 unused recovery codes left.')).toBeTruthy();
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: "I've saved them" }));
    });
    expect(screen.queryByText(FIRST)).toBeNull();
    expect(screen.getByRole('button', { name: 'Replace recovery codes' })).toBeTruthy();
  });

  it('warns when few codes are left', async () => {
    await mount({ recoveryStatus: jest.fn(async () => ({ remaining: 1, created_at: 'x' })) });
    await waitFor(() => expect(screen.getByText('1 unused recovery code left.')).toBeTruthy());
  });
});

describe('smart punctuation in names (#528)', () => {
  const curly = String.fromCodePoint(0x2019);
  const enDash = String.fromCodePoint(0x2013);
  const quotes = [String.fromCodePoint(0x201c), String.fromCodePoint(0x201d)];

  it('maps curly apostrophes and dashes to the plain characters the rule allows', () => {
    expect(plainPunctuation(`Gaurav${curly}s iPhone`)).toBe("Gaurav's iPhone");
    expect(plainPunctuation(`Ana${enDash}Maria`)).toBe('Ana-Maria');
    expect(isValidAssistantName(`Mia${curly}s Friday`)).toBe(true);
  });

  it('still rejects smart quotes (the rule allows no quotes)', () => {
    expect(isValidAssistantName(`${quotes[0]}Friday${quotes[1]}`)).toBe(false);
  });
});

describe('Settings home (Phase 12 D9)', () => {
  async function home(api: Partial<Record<keyof ApiClient, jest.Mock>> = {}) {
    const client = {
      me: jest.fn(async () => ME),
      setToken: jest.fn(),
      newKey: jest.fn(async () => undefined),
      forgetKey: jest.fn(async () => undefined),
      securityReport: jest.fn(async () => SECURITY_REPORT),
      outbound: jest.fn(async () => ({ stopped: false })),
      verifierEvalAvailable: jest.fn(async () => ({ available: false })),
      ...api,
    };
    const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
    await render(
      <AuthProvider store={store} makeClient={() => client as unknown as ApiClient}>
        <SettingsScreen />
      </AuthProvider>,
    );
  }

  it('leads with the Guardian, then Security & control first among the groups', async () => {
    await home();
    expect(await screen.findByText('All clear')).toBeTruthy();
    const links = screen.getAllByRole('link').map((l) => l.props.accessibilityLabel);
    expect(links).toEqual(['Open Security & control', 'Open Assistant', 'Open Connections']);
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeTruthy();
  });

  it('says every condition the Guardian sees, in words', async () => {
    await home({
      securityReport: jest.fn(async () => ({ ...SECURITY_REPORT, kill_switch: true, open_findings: 2 })),
      outbound: jest.fn(async () => ({ stopped: true })),
    });
    expect(
      await screen.findByText(
        'Paused: the kill switch is on. Outbound is stopped: nothing is sent. 2 findings to review',
      ),
    ).toBeTruthy();
    expect(screen.getByText('Alert')).toBeTruthy();
  });

  it('lists Developer only where developer tools are on', async () => {
    await home({ verifierEvalAvailable: jest.fn(async () => ({ available: true })) });
    expect(await screen.findByRole('link', { name: 'Open Developer' })).toBeTruthy();
  });
});

describe('raw browser errors (#628)', () => {
  it('a passkey this browser already holds gets a plain sentence, not the DOMException text', async () => {
    const { messageFor } = jest.requireActual('@/settings/SettingsSections');
    const err = new Error(
      'The user attempted to register an authenticator that contains one of the credentials already registered with the relying party.',
    );
    err.name = 'InvalidStateError';
    expect(messageFor(err)).toBe(PASSKEY_EXISTS);
  });
});

describe('Settings pages load only what they show (#645 review)', () => {
  it('Connections and Developer read neither settings nor devices', async () => {
    const settings = jest.fn(async () => ({ assistant_name: 'Friday', kill_switch: false }));
    const devices = jest.fn(async () => DEVICES);
    const client = {
      me: jest.fn(async () => ME),
      setToken: jest.fn(),
      newKey: jest.fn(async () => undefined),
      forgetKey: jest.fn(async () => undefined),
      settings,
      devices,
      pushConfig: jest.fn(async () => ({ public_key: null, subscribed: false })),
      emailReading: jest.fn(async () => ({ daily_limit: 40, server_cap: 40, effective: 40 })),
      verifierEvalAvailable: jest.fn(async () => ({ available: false })),
      googleStatus: jest.fn(async () => ({ configured: false, connected: false, status: null, receipts: [] })),
    };
    const store: TokenStore = { load: async () => 'jvs_x', save: async () => {}, clear: async () => {} };
    await render(
      <AuthProvider store={store} makeClient={() => client as unknown as ApiClient}>
        <SettingsSection section="connections" />
        <SettingsSection section="developer" />
      </AuthProvider>,
    );
    expect(await screen.findByText(/Developer tools are off/)).toBeTruthy();
    expect(settings).not.toHaveBeenCalled();
    expect(devices).not.toHaveBeenCalled();
  });
});
