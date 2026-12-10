import type { EmailView } from '@/api/client';

/** One line for an item the reader found in an email (a bill and its due
 * date, a meeting, an order or a deadline). Used by the email screen and the
 * Inbox (#391). */
export function itemLine(item: EmailView['items'][number]): string {
  const money = item.amount ? ` ${item.currency} ${item.amount}` : '';
  const when = item.on_date ?? '';
  switch (item.kind) {
    case 'bill':
      return `Bill${money}, due ${when}`;
    case 'meeting':
      return `Meeting on ${when}${item.at_time ? ` at ${item.at_time}` : ''}`;
    case 'order':
      return `Order${money}${when ? `, arriving ${when}` : ''}`;
    default:
      return `Deadline ${when}`;
  }
}

/** How a closed item is marked where it's still listed (#160); null while open. */
export function closedLabel(item: EmailView['items'][number]): string | null {
  if (item.status === 'done') return 'Done';
  if (item.status === 'dismissed') return 'Dismissed';
  return null;
}
