import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";

import { ApiError } from "@/api/client";
import type { ApiClient, EmergencyState, Me } from "@/api/client";
import { payloadLines } from "@/approvals/ApprovalCard";
import { AuthProvider } from "@/auth/AuthContext";
import type { TokenStore } from "@/auth/tokenStore";
import {
  EmergencyCalls,
  callLine,
  emergencyError,
} from "@/emergency/EmergencyCalls";

const ME: Me = {
  user_id: "u",
  display_name: "Owner",
  assistant_name: "Friday",
  device_id: "d1",
};

function state(overrides: Partial<EmergencyState> = {}): EmergencyState {
  return {
    number_set: false,
    number_verified: false,
    number_ending: null,
    standing_status: null,
    standing_approval_id: null,
    verify_approval_id: null,
    test_approval_id: null,
    test_available_at: null,
    provider_configured: true,
    calls_enabled: true,
    calls: [],
    ...overrides,
  };
}

const VERIFIED = {
  number_set: true,
  number_verified: true,
  number_ending: "34",
};

async function mount(api: Partial<Record<keyof ApiClient, jest.Mock>>) {
  const store: TokenStore = {
    load: async () => "jvs_x",
    save: async () => {},
    clear: async () => {},
  };
  const client = {
    me: jest.fn(async () => ME),
    setToken: jest.fn(),
    newKey: jest.fn(async () => undefined),
    forgetKey: jest.fn(async () => undefined),
    approveOptions: jest.fn(async () => ({
      challenge_id: "c",
      options: {},
      payload: {},
    })),
    approveVerify: jest.fn(async () => ({})),
    ...api,
  };
  const passkeys = {
    create: jest.fn(),
    get: jest.fn(async () => ({ id: "cred" })),
  };
  await render(
    <AuthProvider
      store={store}
      makeClient={() => client as unknown as ApiClient}
      passkeys={passkeys}
    >
      <EmergencyCalls />
    </AuthProvider>,
  );
  return { client, passkeys };
}

describe("emergency calls settings (#221)", () => {
  it("saves a number only in international format", async () => {
    const setEmergencyNumber = jest.fn(async () => ({ approval_id: "a1" }));
    await mount({
      emergency: jest.fn(async () => state()),
      setEmergencyNumber,
    });
    await waitFor(() =>
      expect(screen.getByText("No number yet.")).toBeTruthy(),
    );
    const input = screen.getByLabelText(
      "Your phone number, international format",
    );
    await act(async () => {
      fireEvent.changeText(input, "5551234567");
    });
    await act(async () => {
      fireEvent.press(screen.getByText("Save number"));
    });
    expect(setEmergencyNumber).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.changeText(input, "+15551234567");
    });
    await act(async () => {
      fireEvent.press(screen.getByText("Save number"));
    });
    await waitFor(() =>
      expect(setEmergencyNumber).toHaveBeenCalledWith("+15551234567"),
    );
  });

  it("approves the waiting verification call with a passkey, then takes the code", async () => {
    const { client, passkeys } = await mount({
      emergency: jest.fn(async () =>
        state({
          number_set: true,
          number_ending: "34",
          verify_approval_id: "v1",
        }),
      ),
    });
    await waitFor(() =>
      expect(screen.getByText("Approve the verification call")).toBeTruthy(),
    );
    await act(async () => {
      fireEvent.press(screen.getByText("Approve the verification call"));
    });
    await waitFor(() => expect(client.approveVerify).toHaveBeenCalled());
    expect(client.approveOptions).toHaveBeenCalledWith("v1");
    expect(passkeys.get).toHaveBeenCalled();
  });

  it("never shows the whole number, only its ending", async () => {
    await mount({
      emergency: jest.fn(async () =>
        state({ number_set: true, number_ending: "34" }),
      ),
    });
    await waitFor(() => expect(screen.getByText(/••34/)).toBeTruthy());
    expect(
      screen.getByLabelText("The six-digit code from the call"),
    ).toBeTruthy();
  });

  it("turns emergency calls on with a passkey approval of the proposed rule", async () => {
    const proposeStandingCall = jest.fn(async () => ({ approval_id: "s1" }));
    const { client } = await mount({
      emergency: jest.fn(async () => state(VERIFIED)),
      proposeStandingCall,
    });
    await waitFor(() =>
      expect(screen.getByText("Emergency calls: off.")).toBeTruthy(),
    );
    await act(async () => {
      fireEvent.press(screen.getByText("Turn on emergency calls"));
    });
    await waitFor(() =>
      expect(client.approveOptions).toHaveBeenCalledWith("s1"),
    );
    expect(proposeStandingCall).toHaveBeenCalled();
  });

  it("turns them off without a passkey", async () => {
    const withdrawStandingCall = jest.fn(async () => undefined);
    const { passkeys } = await mount({
      emergency: jest.fn(async () =>
        state({
          ...VERIFIED,
          standing_status: "approved",
          standing_approval_id: "s1",
        }),
      ),
      withdrawStandingCall,
    });
    await waitFor(() =>
      expect(screen.getByText("Turn off emergency calls")).toBeTruthy(),
    );
    await act(async () => {
      fireEvent.press(screen.getByText("Turn off emergency calls"));
    });
    await waitFor(() => expect(withdrawStandingCall).toHaveBeenCalled());
    expect(passkeys.get).not.toHaveBeenCalled();
  });

  it("allows one test call an hour", async () => {
    const proposeTestCall = jest.fn(async () => ({ approval_id: "t1" }));
    const later = new Date(Date.now() + 30 * 60_000).toISOString();
    await mount({
      emergency: jest.fn(async () =>
        state({ ...VERIFIED, test_available_at: later }),
      ),
      proposeTestCall,
    });
    await waitFor(() =>
      expect(screen.getByText(/Next test call possible after/)).toBeTruthy(),
    );
    await act(async () => {
      fireEvent.press(screen.getByText("Test call"));
    });
    expect(proposeTestCall).not.toHaveBeenCalled();
  });

  it("says when no phone provider is set up", async () => {
    await mount({
      emergency: jest.fn(async () => state({ provider_configured: false })),
    });
    await waitFor(() =>
      expect(screen.getByText(/No phone provider is set up/)).toBeTruthy(),
    );
  });

  it("words calls, errors and approval cards without data", () => {
    expect(
      callLine({
        created_at: "2026-12-06T10:00:00Z",
        status: "refused",
        reason: "cap_per_day",
      }),
    ).toMatch(/not placed \(the daily limit was reached\)/);
    expect(emergencyError(new ApiError(429, "too_soon"))).toMatch(
      /One test call an hour/,
    );
    expect(emergencyError(new ApiError(400, "wrong_code"))).toMatch(
      /isn't right/,
    );
    const lines = payloadLines({
      action: "call.owner_emergency",
      payload: { wait_minutes: 10, max_per_day: 3, min_gap_minutes: 15 },
    } as never);
    expect(lines.join(" ")).toMatch(/10 minutes.*3 calls a day.*15 minutes/);
  });
});

describe("emergency calls: waiting approvals (#221 review)", () => {
  it("says where the test call waits when the passkey prompt is cancelled", async () => {
    const proposeTestCall = jest.fn(async () => ({ approval_id: "t1" }));
    const cancelled = Object.assign(new Error("cancelled"), {
      name: "NotAllowedError",
    });
    const { passkeys } = await mount({
      emergency: jest.fn(async () => state(VERIFIED)),
      proposeTestCall,
    });
    passkeys.get.mockRejectedValueOnce(cancelled);
    await waitFor(() => expect(screen.getByText("Test call")).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByText("Test call"));
    });
    await waitFor(() =>
      expect(
        screen.getByText(/waits 15 minutes for your approval/),
      ).toBeTruthy(),
    );
    expect(screen.queryByText(/Nothing was changed/)).toBeNull();
  });

  it("offers the waiting test call for approval", async () => {
    const { client } = await mount({
      emergency: jest.fn(async () =>
        state({ ...VERIFIED, test_approval_id: "t1" }),
      ),
    });
    await waitFor(() =>
      expect(screen.getByText("Approve the test call")).toBeTruthy(),
    );
    await act(async () => {
      fireEvent.press(screen.getByText("Approve the test call"));
    });
    await waitFor(() =>
      expect(client.approveOptions).toHaveBeenCalledWith("t1"),
    );
  });

  it("asks for no call while no phone provider is set up", async () => {
    const proposeTestCall = jest.fn();
    await mount({
      emergency: jest.fn(async () =>
        state({ ...VERIFIED, provider_configured: false }),
      ),
      proposeTestCall,
    });
    await waitFor(() => expect(screen.getByText("Test call")).toBeTruthy());
    await act(async () => {
      fireEvent.press(screen.getByText("Test call"));
    });
    expect(proposeTestCall).not.toHaveBeenCalled();
  });
});

describe("emergency alerts with calls off (owner decision 2026-12-06)", () => {
  it("shows calls off, the repeated alerts and the Focus note, and offers no call", async () => {
    const setEmergencyNumber = jest.fn();
    await mount({
      emergency: jest.fn(async () => state({ calls_enabled: false })),
      setEmergencyNumber,
    });
    await waitFor(() =>
      expect(screen.getByText("Phone calls: off.")).toBeTruthy(),
    );
    expect(screen.getByText(/repeated \(5, 15 and 30/)).toBeTruthy();
    expect(screen.getByText(/Settings › Focus/)).toBeTruthy();
    expect(
      screen.queryByLabelText("Your phone number, international format"),
    ).toBeNull();
    expect(screen.queryByText("Test call")).toBeNull();
  });
});
