/**
 * What an approval card shows above its buttons (Phase 12, "Approval card
 * rules"): the risk in words, the verifier result (D4), every field the
 * executor will send, labelled, and what will not happen.
 *
 * The diff is built from the payload itself, not from a list of known
 * fields: a field this file has no label for is still shown, under its own
 * name, so a card can never hide part of what it authorises (#450).
 */
import type { Approval, ListOp, Verification } from '@/api/client';
import { opText } from '@/federation/Lists';
import { formatDateTime, formatRangeIn } from '@/format';

export type Risk = Approval['risk'];

/** The risk as a word: never colour alone. */
export function riskText(risk: Risk): string {
  return `${risk.charAt(0).toUpperCase()}${risk.slice(1)} risk`;
}

/** One labelled field of the diff. ``lines`` are what is added ("+");
 * ``key`` is the payload key it shows (unique, for React keys). */
export interface DiffField {
  key: string;
  label: string;
  lines: string[];
}

/** Labels for the payload's own keys, in the order they are shown. */
const LABELS: Record<string, string> = {
  to: 'To',
  subject: 'Subject',
  body: 'Body',
  thread_id: 'In thread',
  in_reply_to: 'In reply to',
  title: 'Title',
  repo: 'Repository',
  labels: 'Labels',
  urls: 'Pages',
  text: 'Message',
  name: 'Name',
  level: 'Level',
  ops: 'Changes',
  days: 'Days ahead',
  max_per_day: 'Most a day',
  wait_minutes: 'Wait (minutes)',
  min_gap_minutes: 'Gap (minutes)',
  triggers: 'When',
};

/** Keys shown together as one "When" line (a calendar range). */
const RANGE = ['start', 'end', 'time_zone'];

/** A credential: shown as present, never as its value (#450). */
const SECRET = new Set(['invite']);

/** Ids the executor sends that mean nothing to a person: kept, last. */
const IDS = /(^|_)(id|hash)$/;

/** Characters that reorder or hide text: bidi embeddings, overrides and
 * isolates, zero-width marks, and the BOM. A card shows each as a marked
 * placeholder ("[U+202E]"), so what is read is what is sent (#638 review). */
const INVISIBLE = /[\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]/g;

/** ``text`` with every invisible or reordering character shown as a marker. */
export function visible(text: string): string {
  return text.replace(INVISIBLE, (c) => `[U+${c.charCodeAt(0).toString(16).toUpperCase().padStart(4, '0')}]`);
}

function humanise(key: string): string {
  const words = key.replace(/_/g, ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function valueLines(key: string, value: unknown): string[] {
  return rawLines(key, value).map(visible);
}

function rawLines(key: string, value: unknown): string[] {
  if (value === null || value === undefined) return ['(none)'];
  if (key === 'ops' && Array.isArray(value)) return value.map((op) => opText(op as ListOp));
  if (key === 'day_start' || key === 'day_end') return [clockText(value)];
  if (Array.isArray(value)) return value.map((v) => (typeof v === 'string' ? v : JSON.stringify(v)));
  if (typeof value === 'string') return value.split('\n');
  if (typeof value === 'object') return [JSON.stringify(value)];
  return [String(value)];
}

function clockText(minutes: unknown): string {
  const m = typeof minutes === 'number' ? minutes : 0;
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
}

/** Every field the executor will send, labelled, in a stable order. */
export function diffFields(a: Approval): DiffField[] {
  const p = a.payload ?? {};
  const keys = Object.keys(p);
  const out: DiffField[] = [];
  if (RANGE.every((k) => k in p)) {
    out.push({
      key: 'start',
      label: 'When',
      lines: [
        `${formatRangeIn(String(p.start ?? ''), String(p.end ?? ''), String(p.time_zone ?? ''))} (${String(p.time_zone ?? '')})`,
      ],
    });
  }
  const shown = new Set(RANGE.every((k) => k in p) ? RANGE : []);
  const known = Object.keys(LABELS).filter((k) => k in p);
  const rest = keys.filter((k) => !shown.has(k) && !(k in LABELS));
  const named = rest.filter((k) => !IDS.test(k));
  const ids = rest.filter((k) => IDS.test(k));
  for (const key of [...known, ...named, ...ids]) {
    if (SECRET.has(key)) {
      out.push({ key, label: humanise(key), lines: ['(sent, not shown: it works like a password)'] });
      continue;
    }
    out.push({ key, label: LABELS[key] ?? humanise(key), lines: valueLines(key, p[key]) });
  }
  return out;
}

/** What will not happen, said plainly ("Draft only. Not sent."). */
const WONT: Record<string, string> = {
  'email.draft.create': 'Draft only. Not sent.',
  'calendar.event.create': 'No guests are invited and Google sends no invitation.',
  'github.issue.create': 'Nothing else on GitHub is touched.',
  'web.fetch': 'Nothing is sent to these pages; links in them are not opened.',
  'federation.message': 'Nothing else is sent.',
  'federation.pair': 'Nothing of yours but the keys, the address and the name is sent.',
  'federation.accept': 'Nothing else is sent.',
  'federation.unpair_notice': 'Nothing else is sent.',
  'federation.key_rotation': 'Nothing else is sent.',
  'federation.freebusy_query': 'Nothing of yours is sent.',
  'federation.freebusy_answer': 'No titles, places or attendees are shared.',
  'federation.meeting_request': 'Only the times are sent. No guests are invited.',
  'federation.meeting_accept': 'No guests are invited and Google sends no invitation.',
  'federation.meeting_decline': 'Nothing else is sent.',
  'federation.list_change': 'Their owner decides whether to apply it.',
  'federation.list_apply': 'Only your copy changes. Nothing is sent.',
  'call.owner_verify': 'No other number is called.',
  'call.owner_test': 'No other number is called.',
  'call.owner_emergency': 'No other number is called. The call says only that there is an alert.',
};

export function wontHappen(a: Approval): string {
  return WONT[a.action] ?? 'Nothing else is sent or changed.';
}

/** When it expires, or that it doesn't. */
export function expiryText(a: Approval): string {
  return a.expires_at ? `Expires ${formatDateTime(a.expires_at)}` : "Doesn't expire";
}

/** The verifier result in words (D4). It checked the result that proposed
 * this (the research that named the pages), not the payload itself, and
 * says so (#638 review). No verification says so plainly. */
export function verifierText(v: Verification | null | undefined): string {
  if (!v) return verifierHead(v);
  const levels = v.levels.map((l) => l.level).join(', ');
  return `${verifierHead(v)} · ${levels || 'no checks'} · ${v.confidence} confidence`;
}

/** The verifier result in one or two words, for the list. */
export function verifierHead(v: Verification | null | undefined): string {
  if (!v) return 'Not verified';
  return v.passed ? 'Research verified' : "Research didn't pass verification";
}

export function verifierTone(v: Verification | null | undefined): 'ok' | 'warn' | 'danger' | 'neutral' {
  if (!v) return 'neutral';
  if (!v.passed) return 'danger';
  return v.confidence === 'low' ? 'warn' : 'ok';
}
