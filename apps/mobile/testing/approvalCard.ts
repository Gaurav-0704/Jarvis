/**
 * Test helper: put the whole approval card on screen, as a layout pass
 * does in the app, so Approve can be enabled (Phase 12 slice 3).
 */
import { act, fireEvent } from '@testing-library/react-native';

type Screen = { getAllByTestId(id: string): unknown[] };

/** The card at ``index`` (default the last one) fits its view. */
export async function showWholeCard(screen: Screen, index = -1): Promise<void> {
  const scrolls = screen.getAllByTestId('approval-scroll');
  const el = scrolls.at(index) as Parameters<typeof fireEvent>[0];
  await act(async () => {
    fireEvent(el, 'layout', { nativeEvent: { layout: { x: 0, y: 0, width: 400, height: 800 } } });
    fireEvent(el, 'contentSizeChange', 400, 600);
  });
}

/** The card is taller than its view: only scrolling to the end shows it all. */
export async function scrollCardToEnd(screen: Screen, index = -1): Promise<void> {
  const scrolls = screen.getAllByTestId('approval-scroll');
  const el = scrolls.at(index) as Parameters<typeof fireEvent>[0];
  await act(async () => {
    fireEvent.scroll(el, {
      nativeEvent: {
        contentOffset: { x: 0, y: 1200 },
        layoutMeasurement: { width: 400, height: 800 },
        contentSize: { width: 400, height: 2000 },
      },
    });
  });
}
