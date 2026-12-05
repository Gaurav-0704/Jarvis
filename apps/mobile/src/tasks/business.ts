/** On a business task, one tap asks the Board for a judgment call on the
 * options laid out in it (#141). The server recognises exactly this text;
 * nothing else starts the Board. */
export const BUSINESS_QUICK = [{ label: 'Ask the board', body: 'Ask the board' }] as const;
