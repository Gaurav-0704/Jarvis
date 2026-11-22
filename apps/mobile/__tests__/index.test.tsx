import { render, screen } from '@testing-library/react-native';

import Index from '../app/index';

it('renders the placeholder without a hard-coded assistant name', async () => {
  await render(<Index />);
  expect(screen.getByRole('header')).toHaveTextContent('Assistant');
  expect(screen.queryByText(/jarvis/i)).toBeNull();
});
