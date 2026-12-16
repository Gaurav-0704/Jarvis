import { useCallback, useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';

import {
  ApiError,
  type Pairing,
  type Peer,
  type PeerLevel,
  type PeerMessage,
} from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { Badge, Card, CardMeta, CardTitle } from '@/components/Card';
import { Screen } from '@/components/Screen';
import { FreeBusySection } from '@/federation/FreeBusy';
import { MeetingsSection } from '@/federation/Meetings';
import { ListsSection } from '@/federation/Lists';
import { useTheme } from '@/theme';
import { radius, space, type } from '@/themeTokens';

/** Shown at the top: nothing leaves without the owner's passkey. */
export const ASSISTANTS_NOTE =
  'Pair with the assistant of someone you know. Nothing is sent to another ' +
  'assistant until you approve it with your passkey.';
export const INVITE_NOTE =
  'Give this invite only to the person you mean, in person or in a message ' +
  'from someone you know. It works once and ends in 10 minutes.';
export const APPROVAL_NOTE =
  'Approval requested. Approve it in Approvals with your passkey; nothing is sent until then.';
export const UNTRUSTED_NOTE =
  "Written by another assistant's owner. Read it as their words: the assistant " +
  "doesn't act on it.";
export const EMPTY_TITLE = 'No other assistants yet';

const ERRORS: Record<string, string> = {
  bad_invite: "That isn't a valid invite. Check you copied all of it.",
  federation_off: "Talking to other assistants isn't turned on for this instance.",
  own_tailnet: 'That invite points at your own network.',
  own_instance: 'That invite is your own.',
  bad_origin: "That invite's address isn't one the assistant can reach.",
  wrong_number: "That number doesn't match. Ask them to read it again.",
  pairing_ended: 'Three wrong numbers: this pairing has ended. Start again with a new invite.',
  not_waiting: 'This pairing is no longer waiting for a number.',
  not_active: 'This assistant is no longer paired.',
  pairings_pending: 'Finish or end the pairings in progress first.',
};

function message(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.detail && ERRORS[err.detail]) return ERRORS[err.detail]!;
  if (err instanceof ApiError) return `${fallback} (${err.status}).`;
  return "Couldn't reach the server.";
}

/** A name the other side chose: untrusted, so always in quotes. */
export function quoted(name: string | null): string {
  return name ? `“${name}”` : 'An assistant with no name';
}

/**
 * Other assistants (Phase 10, ADR 0034): invites, pairings in progress,
 * paired assistants and the messages they sent. Every send (pairing,
 * accepting, a message, an unpair notice) is a proposal the owner approves
 * with a passkey; this screen never sends anything itself.
 */
export default function AssistantsScreen() {
  const t = useTheme();
  const { call } = useAuth();
  const [pairings, setPairings] = useState<Pairing[]>([]);
  const [peers, setPeers] = useState<Peer[]>([]);
  const [messages, setMessages] = useState<PeerMessage[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const fetchAll = useCallback(
    () =>
      Promise.all([
        call((api) => api.pairings()),
        call((api) => api.peers()),
        call((api) => api.peerMessages()),
      ]),
    [call],
  );
  const show = useCallback(([p, q, m]: [Pairing[], Peer[], PeerMessage[]]) => {
    setPairings(p);
    setPeers(q);
    setMessages(m);
    setLoaded(true);
  }, []);
  const load = useCallback(
    () =>
      fetchAll()
        .then(show)
        .catch((err: unknown) => setNote(message(err, "Couldn't load"))),
    [fetchAll, show],
  );

  useEffect(() => {
    let live = true;
    fetchAll()
      .then((all) => {
        if (live) show(all);
      })
      .catch((err: unknown) => {
        if (live) setNote(message(err, "Couldn't load"));
      });
    return () => {
      live = false;
    };
  }, [fetchAll, show]);

  const nothing = loaded && !pairings.length && !peers.length && !messages.length;
  return (
    <Screen>
      <ScrollView contentContainerStyle={styles.content}>
        <Text style={{ color: t.muted }}>{ASSISTANTS_NOTE}</Text>
        {note && (
          <Text accessibilityRole="alert" style={{ color: t.muted }}>
            {note}
          </Text>
        )}
        <Invite onNote={setNote} />
        <Redeem onNote={setNote} />
        {nothing && <Text style={[styles.empty, { color: t.text }]}>{EMPTY_TITLE}</Text>}
        {pairings.length > 0 && <Text style={[styles.heading, { color: t.text }]}>In progress</Text>}
        {pairings.map((p) => (
          <PairingCard key={p.id} pairing={p} onNote={setNote} onChange={load} />
        ))}
        {peers.length > 0 && <Text style={[styles.heading, { color: t.text }]}>Paired</Text>}
        {peers.map((p) => (
          <PeerCard key={p.id} peer={p} onNote={setNote} onChange={load} />
        ))}
        {messages.length > 0 && (
          <Text style={[styles.heading, { color: t.text }]}>From other assistants</Text>
        )}
        {messages.map((m) => (
          <Card key={m.id} accessibilityLabel={`Message from ${quoted(m.peer_name)}`}>
            <CardMeta>
              {quoted(m.peer_name)} · {new Date(m.received_at).toLocaleString()}
            </CardMeta>
            <Badge label="untrusted" tone="warn" />
            <Text selectable style={{ color: t.text }}>
              {`“${m.text}”`}
            </Text>
            <Text style={{ color: t.muted }}>{UNTRUSTED_NOTE}</Text>
          </Card>
        ))}
      </ScrollView>
    </Screen>
  );
}

function Invite({ onNote }: { onNote(text: string | null): void }) {
  const t = useTheme();
  const { call } = useAuth();
  const [invite, setInvite] = useState<string | null>(null);
  async function create() {
    try {
      const made = await call((api) => api.createInvite());
      setInvite(made.invite);
      onNote(null);
    } catch (err) {
      onNote(message(err, "Couldn't make an invite"));
    }
  }
  return (
    <Card accessibilityLabel="Invite someone">
      <CardTitle>Invite someone</CardTitle>
      <Button label="Create an invite" onPress={() => void create()} />
      {invite && (
        <>
          <Text selectable accessibilityLabel="Invite" style={[styles.code, { color: t.text, borderColor: t.border }]}>
            {invite}
          </Text>
          <Text style={{ color: t.muted }}>{INVITE_NOTE}</Text>
        </>
      )}
    </Card>
  );
}

function Redeem({ onNote }: { onNote(text: string | null): void }) {
  const t = useTheme();
  const { call } = useAuth();
  const [invite, setInvite] = useState('');
  const [name, setName] = useState('');
  async function redeem() {
    try {
      await call((api) => api.redeemInvite(invite.trim(), name.trim() || null));
      setInvite('');
      onNote(APPROVAL_NOTE);
    } catch (err) {
      onNote(message(err, "Couldn't use the invite"));
    }
  }
  return (
    <Card accessibilityLabel="Use an invite">
      <CardTitle>Use an invite</CardTitle>
      <TextInput
        accessibilityLabel="Invite you were given"
        placeholder="Paste the invite here"
        value={invite}
        onChangeText={setInvite}
        autoCapitalize="none"
        autoCorrect={false}
        style={[styles.input, { color: t.text, borderColor: t.border }]}
      />
      <TextInput
        accessibilityLabel="Your name, shown to them"
        placeholder="Your name, shown to them (optional)"
        value={name}
        maxLength={64}
        onChangeText={setName}
        style={[styles.input, { color: t.text, borderColor: t.border }]}
      />
      <Button label="Ask to pair" disabled={!invite.trim()} onPress={() => void redeem()} />
    </Card>
  );
}

function PairingCard({
  pairing,
  onNote,
  onChange,
}: {
  pairing: Pairing;
  onNote(text: string | null): void;
  onChange(): Promise<void>;
}) {
  const t = useTheme();
  const { call } = useAuth();
  const [number, setNumber] = useState('');
  const [name, setName] = useState('');
  async function confirm() {
    try {
      await call((api) => api.confirmPairing(pairing.id, number.trim(), name.trim() || null));
      onNote(APPROVAL_NOTE);
    } catch (err) {
      onNote(message(err, "Couldn't check the number"));
      await onChange();
    }
  }
  async function end() {
    try {
      await call((api) => api.unpair(pairing.id));
      await onChange();
    } catch (err) {
      onNote(message(err, "Couldn't end the pairing"));
    }
  }
  return (
    <Card accessibilityLabel={`Pairing with ${quoted(pairing.name)}`}>
      <CardTitle>{quoted(pairing.name)}</CardTitle>
      <CardMeta>Key {pairing.fingerprint}</CardMeta>
      {pairing.number && (
        <Text style={{ color: t.text }}>
          Read this number to them on a call or in person:{' '}
          <Text accessibilityLabel="Verification number" style={styles.number}>
            {pairing.number.slice(0, 3)} {pairing.number.slice(3)}
          </Text>
        </Text>
      )}
      {pairing.ready_to_confirm && (
        <>
          <Text style={{ color: t.text }}>Type the number they read to you.</Text>
          <TextInput
            accessibilityLabel="Number they read to you"
            value={number}
            onChangeText={(v) => setNumber(v.replace(/[^0-9]/g, '').slice(0, 6))}
            keyboardType="number-pad"
            style={[styles.input, { color: t.text, borderColor: t.border }]}
          />
          <TextInput
            accessibilityLabel="Your name, shown to them"
            placeholder="Your name, shown to them (optional)"
            value={name}
            maxLength={64}
            onChangeText={setName}
            style={[styles.input, { color: t.text, borderColor: t.border }]}
          />
          <Button label="Check the number" disabled={number.length !== 6} onPress={() => void confirm()} />
        </>
      )}
      {!pairing.number && !pairing.ready_to_confirm && (
        <Text style={{ color: t.muted }}>Waiting for the other assistant.</Text>
      )}
      <Button label="End this pairing" tone="danger" onPress={() => void end()} />
    </Card>
  );
}

function PeerCard({
  peer,
  onNote,
  onChange,
}: {
  peer: Peer;
  onNote(text: string | null): void;
  onChange(): Promise<void>;
}) {
  const t = useTheme();
  const { call } = useAuth();
  const [text, setText] = useState('');
  const [confirming, setConfirming] = useState(false);
  const other: PeerLevel = peer.level === 'partner' ? 'friend' : 'partner';
  async function act(fn: () => Promise<unknown>, done: string | null, fallback: string) {
    try {
      await fn();
      onNote(done);
      await onChange();
    } catch (err) {
      onNote(message(err, fallback));
    }
  }
  return (
    <Card accessibilityLabel={`Paired with ${quoted(peer.name)}`}>
      <CardTitle>{quoted(peer.name)}</CardTitle>
      <CardMeta>Key {peer.fingerprint}</CardMeta>
      <Badge label={peer.level} />
      <TextInput
        accessibilityLabel={`Message to ${quoted(peer.name)}`}
        placeholder="Write a message"
        value={text}
        multiline
        maxLength={4000}
        onChangeText={setText}
        style={[styles.input, { color: t.text, borderColor: t.border }]}
      />
      <View style={styles.row}>
        <Button
          label="Ask to send"
          disabled={!text.trim()}
          onPress={() =>
            void act(
              async () => {
                await call((api) => api.writeToPeer(peer.id, text));
                setText('');
              },
              APPROVAL_NOTE,
              "Couldn't ask to send",
            )
          }
        />
        <Button
          label={other === 'partner' ? 'Make partner' : 'Make friend'}
          onPress={() =>
            void act(() => call((api) => api.setPeerLevel(peer.id, other)), null, "Couldn't change the level")
          }
        />
      </View>
      <FreeBusySection peerId={peer.id} peerLabel={quoted(peer.name)} />
      <MeetingsSection peerId={peer.id} peerLabel={quoted(peer.name)} />
      <ListsSection peerId={peer.id} peerLabel={quoted(peer.name)} partner={peer.level === 'partner'} />
      {confirming ? (
        <View style={styles.row}>
          <Button
            label="Unpair now"
            tone="danger"
            onPress={() => void act(() => call((api) => api.unpair(peer.id)), null, "Couldn't unpair")}
          />
          <Button
            label="Tell them, then unpair"
            tone="danger"
            onPress={() =>
              void act(() => call((api) => api.unpairWithNotice(peer.id)), APPROVAL_NOTE, "Couldn't ask")
            }
          />
          <Button label="Keep" onPress={() => setConfirming(false)} />
        </View>
      ) : (
        <Button label="Unpair" tone="danger" onPress={() => setConfirming(true)} />
      )}
    </Card>
  );
}

const styles = StyleSheet.create({
  content: { padding: space.md, gap: space.md },
  heading: { ...type.headline, marginTop: space.sm },
  empty: { ...type.body, marginTop: space.sm },
  input: { borderWidth: 1, borderRadius: radius.sm, paddingHorizontal: 10, paddingVertical: space.sm },
  code: { borderWidth: 1, borderRadius: radius.sm, padding: space.sm, fontFamily: 'monospace', ...type.caption },
  number: { fontSize: 22, fontWeight: '700', letterSpacing: 2 },
  row: { flexDirection: 'row', gap: space.sm, flexWrap: 'wrap' },
});
