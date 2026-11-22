import { apiBaseUrl } from '@/config';

describe('apiBaseUrl', () => {
  const original = process.env.EXPO_PUBLIC_API_URL;
  afterEach(() => {
    process.env.EXPO_PUBLIC_API_URL = original;
  });

  it('defaults to the local core', () => {
    delete process.env.EXPO_PUBLIC_API_URL;
    expect(apiBaseUrl()).toBe('http://localhost:8000');
  });

  it('strips trailing slashes', () => {
    process.env.EXPO_PUBLIC_API_URL = 'https://core.example.test///';
    expect(apiBaseUrl()).toBe('https://core.example.test');
  });
});
