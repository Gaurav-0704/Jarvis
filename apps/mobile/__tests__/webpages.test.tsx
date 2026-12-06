import { act, fireEvent, render, screen } from '@testing-library/react-native';
import type { ReactElement } from 'react';

import { ApiError, type ApiClient, type Approval, type Me, type WebPage } from '@/api/client';
import { payloadLines } from '@/approvals/ApprovalCard';
import { AuthProvider } from '@/auth/AuthContext';
import type { TokenStore } from '@/auth/tokenStore';
import { WebPages } from '@/tasks/WebPages';

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), back: jest.fn() }),
  useFocusEffect: () => undefined,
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

async function type(value: string) {
  await act(async () => {
    fireEvent.changeText(screen.getByPlaceholderText('One page link per line'), value);
  });
}

const page = (over: Partial<WebPage> = {}): WebPage => ({
  id: 'p1',
  position: 0,
  url: 'https://shop.example/pricing',
  status: 'fetched',
  error: null,
  content_type: 'html',
  chars: 1200,
  flags: ['hidden:display'],
  fetched_at: '2026-12-06T10:00:00Z',
  ...over,
});

describe('Web pages on a Business task (ADR 0028)', () => {
  it('proposes the pasted links and never shows page text', async () => {
    const proposeWebFetch = jest.fn(async (urls: string[]) => ({
      approval_id: 'a1',
      urls,
    }));
    const webPages = jest.fn(async () => ({
      items: [page(), page({ id: 'p2', position: 1, url: 'https://x.example/', status: 'failed', error: 'http_404', chars: 0, flags: [], content_type: null })],
      retention_days: 30,
    }));
    await mount(<WebPages taskId="t1" />, { proposeWebFetch, webPages });

    expect(await screen.findByText('https://shop.example/pricing')).toBeTruthy();
    expect(screen.getByText('read, 1200 characters, hidden text removed')).toBeTruthy();
    expect(screen.getByText('failed (the site answered 404)')).toBeTruthy();

    await type('https://shop.example/a\n\n  https://shop.example/b  \n');
    await act(async () => {
      fireEvent.press(screen.getByLabelText('Ask to read these pages'));
    });
    expect(proposeWebFetch).toHaveBeenCalledWith(
      ['https://shop.example/a', 'https://shop.example/b'],
      't1',
    );
    expect(await screen.findByText(/Approval requested for 2 pages/)).toBeTruthy();
  });

  it('explains a refused link and refuses more than five', async () => {
    const proposeWebFetch = jest.fn(async () => {
      throw new ApiError(422, 'url_query');
    });
    const webPages = jest.fn(async () => ({ items: [], retention_days: 30 }));
    await mount(<WebPages taskId="t1" />, { proposeWebFetch, webPages });

    await screen.findByText(/Paste up to five/);
    await type('https://shop.example/?q=1');
    await act(async () => {
      fireEvent.press(screen.getByLabelText('Ask to read these pages'));
    });
    expect(await screen.findByText(/can carry data out/)).toBeTruthy();

    await type(Array.from({ length: 6 }, (_, i) => `https://shop.example/${i}`).join('\n'));
    await act(async () => {
      fireEvent.press(screen.getByLabelText('Ask to read these pages'));
    });
    expect(proposeWebFetch).toHaveBeenCalledTimes(1);
    expect(await screen.findByText('Paste between 1 and 5 links.')).toBeTruthy();
  });
});

describe('deleting page text (#269)', () => {
  it('deletes the page text of a task and shows it as deleted', async () => {
    let purged = false;
    const webPages = jest.fn(async () => ({
      items: [page(purged ? { status: 'purged', chars: 1200 } : {})],
      retention_days: 30,
    }));
    const purgeWebPages = jest.fn(async () => {
      purged = true;
      return { purged: 1 };
    });
    await mount(<WebPages taskId="t1" />, { webPages, purgeWebPages });
    expect(await screen.findByText(/deleted after 30 days/)).toBeTruthy();
    await act(async () => {
      fireEvent.press(await screen.findByLabelText('Delete page text'));
    });
    expect(purgeWebPages).not.toHaveBeenCalled(); // asks first
    await act(async () => {
      fireEvent.press(screen.getByLabelText('Keep them'));
    });
    expect(purgeWebPages).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.press(screen.getByLabelText('Delete page text'));
    });
    await act(async () => {
      fireEvent.press(screen.getByLabelText('Yes, delete'));
    });
    expect(purgeWebPages).toHaveBeenCalledWith('t1');
    expect(await screen.findByText('Deleted the text of 1 page.')).toBeTruthy();
    expect(await screen.findByText('text deleted')).toBeTruthy();
    expect(screen.queryByLabelText('Delete page text')).toBeNull();
  });
});

describe('the web.fetch approval card', () => {
  it('lists every URL the passkey signs', () => {
    const a = {
      action: 'web.fetch',
      payload: { urls: ['https://shop.example/a', 'https://news.example/b'] },
    } as unknown as Approval;
    expect(payloadLines(a)).toEqual([
      'Read 2 web pages for research. Nothing is sent; links in them are not opened.',
      '• https://shop.example/a',
      '• https://news.example/b',
    ]);
  });
});
