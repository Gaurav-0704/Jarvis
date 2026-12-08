/** #390 review: deciding an approval refreshes the Approvals badge at once. */
import { act, fireEvent, render, screen } from '@testing-library/react-native';

import type { Approval } from '@/api/client';

import { LiveApproval } from '../app/(tabs)/approvals';

const mockRefresh = jest.fn();
jest.mock('@/badges', () => ({ refreshBadges: () => mockRefresh() }));
const mockReject = jest.fn();
jest.mock('@/auth/AuthContext', () => ({
  useAuth: () => ({
    call: (fn: (api: unknown) => Promise<unknown>) => fn({ rejectApproval: mockReject }),
    approve: jest.fn(),
  }),
}));

const PENDING = {
  id: 'a1',
  task_id: null,
  action: 'email.draft.create',
  target: 'Draft to bills@power.example',
  summary: 'Create a Gmail draft reply (not sent)',
  risk: 'medium',
  status: 'pending',
  created_at: '2026-12-05T10:00:00Z',
  expires_at: null,
  decided_at: null,
  payload: { to: 'bills@power.example', subject: 'Re: Your bill', body: 'I will pay Friday.' },
  exec_status: 'none',
  executable: true,
} as unknown as Approval;

it('rejecting refreshes the badge', async () => {
  mockReject.mockResolvedValue({ ...PENDING, status: 'rejected' });
  await render(<LiveApproval approval={PENDING} />);
  await act(async () => {
    fireEvent.press(screen.getByLabelText(`Reject: ${PENDING.summary}`));
  });
  expect(mockReject).toHaveBeenCalledTimes(1);
  expect(mockRefresh).toHaveBeenCalledTimes(1);
});
