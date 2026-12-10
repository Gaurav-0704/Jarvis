import { useCallback, useEffect, useState } from 'react';
import { StyleSheet, Text, TextInput, View } from 'react-native';

import {
  ApiError,
  type ListChange,
  type ListOp,
  type ListOpIn,
  type SharedList,
  type UnsentListChange,
} from '@/api/client';
import { useAuth } from '@/auth/AuthContext';
import { Button } from '@/components/Button';
import { useTheme } from '@/theme';

/** Lines one change can carry (as the server checks). */
export const MAX_OPS = 20;
export const PROPOSED_NOTE =
  'Approval requested. Approve it in Approvals with your passkey; nothing is sent or changed until then.';
export const APPLY_NOTE =
  'Approval requested. Approve it in Approvals with your passkey; your list changes only then.';
export const PARTNER_NOTE =
  'Shared lists are for Partner assistants. Each change is sent only once you approve it, and theirs change your list only once you approve them.';
export const TOO_MANY_LINES_NOTE = `Only the first ${MAX_OPS} lines are added at once.`;

const ERRORS: Record<string, string> = {
  federation_off: "Talking to other assistants isn't turned on for this instance.",
  not_active: 'This assistant is no longer paired.',
  not_partner: 'Shared lists are for Partner assistants.',
  too_many_lists: 'You already share as many lists as allowed with this assistant.',
  list_full: 'This list is full.',
  unknown_item: 'That line is no longer on the list.',
  not_open: 'This change can no longer be applied.',
  apply_pending: 'Applying it is already waiting for your approval in Approvals.',
  already_again: 'It was already sent again.',
  not_failed: 'This change was not refused or lost.',
  no_list: 'That list is gone.',
  bad_name: "That name can't be used (one line).",
  bad_op: "That line can't be used (one line, up to 200 characters).",
};

type Act = (fn: () => Promise<unknown>, done: string, fallback: string) => Promise<boolean>;

function failed(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.detail && ERRORS[err.detail]) return ERRORS[err.detail]!;
  if (err instanceof ApiError) return `${fallback} (${err.status}).`;
  return "Couldn't reach the server.";
}

function lines(typed: string): string[] {
  return typed
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

/** The lines typed into the add box, one per line, as add ops. */
export function addOps(typed: string): ListOpIn[] {
  return lines(typed)
    .slice(0, MAX_OPS)
    .map((text) => ({ op: 'add', text }));
}

/** One change, as plain words. Text is quoted; a tick or removal names the
 * line on your copy when the server says which (`line`). */
export function opText(op: ListOp): string {
  if (op.op === 'add') return `Add "${op.text ?? ''}"`;
  let which = 'a line';
  if (op.line === null) which = 'a line not on your list';
  else if (typeof op.line === 'string') which = `"${op.line}"`;
  if (op.op === 'done') return `${op.done ? 'Tick' : 'Untick'} ${which}`;
  return `Remove ${which}`;
}

/** What happened to a change you signed that didn't arrive. */
export function unsentStatus(u: UnsentListChange): string {
  return u.refused
    ? "Refused by their assistant: it doesn't have this change."
    : `Not delivered (${u.error ?? 'error'}). Their assistant may have it already; sending it again adds no line twice.`;
}

export function changeStatus(c: ListChange): string {
  if (c.status === 'applied') {
    if (c.reason === 'nothing_matched') return 'Applied: nothing matched your list. Your copies may differ.';
    if (c.reason === 'partly_applied')
      return `Applied, except ${c.skipped ?? 0} that didn't match your list. Your copies may differ.`;
    return 'Applied to your list.';
  }
  if (c.status === 'declined') return 'Declined.';
  if (c.status === 'applying') return 'Applying.';
  if (c.status === 'failed') return `Couldn't apply (${c.reason ?? 'error'}).`;
  if (c.approval_status === 'pending') return 'Waiting for your approval.';
  if (c.reason === 'interrupted') return 'Not applied (interrupted). You can apply it again.';
  return 'Not applied.';
}

function ListBox({
  list,
  peerLabel,
  partner,
  act,
}: {
  list: SharedList;
  peerLabel: string;
  partner: boolean;
  act: Act;
}) {
  const t = useTheme();
  const { call } = useAuth();
  const [typed, setTyped] = useState('');
  const ops = addOps(typed);
  const tooMany = lines(typed).length > MAX_OPS;
  const shown = (text: string, ref: string) => (ref.startsWith('peer_message:') ? `"${text}"` : text);
  return (
    <View accessibilityLabel={`List ${list.name}`} style={styles.box}>
      <Text style={[styles.heading, { color: t.text }]}>
        {list.origin === 'mine' ? list.name : `"${list.name}" (started by ${peerLabel})`}
      </Text>
      {list.items.length === 0 ? (
        <Text style={{ color: t.muted }}>No lines yet.</Text>
      ) : (
        list.items.map((item) => (
          <View key={item.item_id} style={styles.row}>
            <Text style={{ color: t.text }}>
              {`${item.done ? '[x]' : '[ ]'} ${shown(item.text, item.ref)}`}
            </Text>
            {partner && (
              <>
                <Button
                  label={`${item.done ? 'Untick' : 'Tick'} "${item.text}"`}
                  onPress={() =>
                    void act(
                      () =>
                        call((api) =>
                          api.changeList(list.id, [
                            { op: 'done', item: item.item_id, done: !item.done },
                          ]),
                        ),
                      PROPOSED_NOTE,
                      "Couldn't change the list",
                    )
                  }
                />
                <Button
                  label={`Remove "${item.text}"`}
                  tone="danger"
                  onPress={() =>
                    void act(
                      () =>
                        call((api) => api.changeList(list.id, [{ op: 'remove', item: item.item_id }])),
                      PROPOSED_NOTE,
                      "Couldn't change the list",
                    )
                  }
                />
              </>
            )}
          </View>
        ))
      )}
      {partner && (
        <>
          <TextInput
            accessibilityLabel={`Lines to add to ${list.name}`}
            placeholder="Lines to add, one per line"
            value={typed}
            multiline
            onChangeText={setTyped}
            style={[styles.input, { color: t.text, borderColor: t.border }]}
          />
          {tooMany && <Text style={{ color: t.muted }}>{TOO_MANY_LINES_NOTE}</Text>}
          <Button
            label={`Add ${ops.length === 1 ? '1 line' : `${ops.length} lines`}`}
            disabled={ops.length === 0}
            onPress={() =>
              void act(
                () => call((api) => api.changeList(list.id, ops)),
                PROPOSED_NOTE,
                "Couldn't change the list",
              ).then((ok) => {
                if (ok) setTyped('');
              })
            }
          />
        </>
      )}
    </View>
  );
}

export function ListsSection({
  peerId,
  peerLabel,
  partner,
}: {
  peerId: string;
  peerLabel: string;
  partner: boolean;
}) {
  const t = useTheme();
  const { call } = useAuth();
  const [lists, setLists] = useState<SharedList[]>([]);
  const [changes, setChanges] = useState<ListChange[]>([]);
  const [unsent, setUnsent] = useState<UnsentListChange[]>([]);
  const [name, setName] = useState('');
  const [note, setNote] = useState<string | null>(null);

  const fetchAll = useCallback(() => call((api) => api.peerLists(peerId)), [call, peerId]);
  const load = useCallback(
    () =>
      fetchAll()
        .then((got) => {
          setLists(got.lists);
          setChanges(got.changes);
          setUnsent(got.unsent);
        })
        .catch((err: unknown) => setNote(failed(err, "Couldn't load lists"))),
    [fetchAll],
  );

  useEffect(() => {
    let live = true;
    fetchAll()
      .then((got) => {
        if (!live) return;
        setLists(got.lists);
        setChanges(got.changes);
        setUnsent(got.unsent);
      })
      .catch((err: unknown) => {
        if (live) setNote(failed(err, "Couldn't load lists"));
      });
    return () => {
      live = false;
    };
  }, [fetchAll]);

  const act: Act = useCallback(
    async (fn, done, fallback) => {
      try {
        await fn();
        setNote(done);
        await load();
        return true;
      } catch (err) {
        setNote(failed(err, fallback));
        return false;
      }
    },
    [load],
  );

  return (
    <View accessibilityLabel={`Lists with ${peerLabel}`} style={styles.box}>
      <Text style={[styles.heading, { color: t.text }]}>Shared lists</Text>
      {!partner && <Text style={{ color: t.muted }}>{PARTNER_NOTE}</Text>}
      {changes.length > 0 && (
        <>
          <Text style={[styles.heading, { color: t.text }]}>{`Changes from ${peerLabel}`}</Text>
          {changes.map((c) => (
            <View key={c.id} accessibilityLabel={`Change to "${c.name}"`}>
              <Text style={{ color: t.text }}>{`To "${c.name}": ${c.ops.map(opText).join('; ')}`}</Text>
              <Text style={{ color: t.muted }}>{`${changeStatus(c)} (${c.ref})`}</Text>
              {partner && c.can_apply && (
                <View style={styles.row}>
                  <Button
                    label="Apply"
                    onPress={() =>
                      void act(
                        () => call((api) => api.applyListChange(c.id)),
                        APPLY_NOTE,
                        "Couldn't apply",
                      )
                    }
                  />
                  <Button
                    label="Decline change"
                    tone="danger"
                    onPress={() =>
                      void act(
                        () => call((api) => api.declineListChange(c.id)),
                        'Declined. Nothing changes.',
                        "Couldn't decline",
                      )
                    }
                  />
                </View>
              )}
            </View>
          ))}
        </>
      )}
      {unsent.length > 0 && (
        <>
          <Text style={[styles.heading, { color: t.text }]}>{"Changes that didn't arrive"}</Text>
          {unsent.map((u) => (
            <View
              key={u.approval_id}
              accessibilityLabel={`${u.refused ? 'Refused' : 'Not delivered'}: "${u.name}"`}
            >
              <Text style={{ color: t.text }}>{`To "${u.name}": ${u.ops.map(opText).join('; ')}`}</Text>
              <Text style={{ color: t.muted }}>{unsentStatus(u)}</Text>
              {partner && (
                <Button
                  label="Send again"
                  onPress={() =>
                    void act(
                      () => call((api) => api.sendListAgain(u.approval_id)),
                      PROPOSED_NOTE,
                      "Couldn't send it again",
                    )
                  }
                />
              )}
            </View>
          ))}
        </>
      )}
      {lists.map((list) => (
        <ListBox key={list.id} list={list} peerLabel={peerLabel} partner={partner} act={act} />
      ))}
      {partner && (
        <View style={styles.row}>
          <TextInput
            accessibilityLabel="New list name"
            placeholder="New list, for example Groceries"
            value={name}
            maxLength={60}
            onChangeText={setName}
            style={[styles.input, { color: t.text, borderColor: t.border }]}
          />
          <Button
            label="Start list"
            disabled={name.trim().length === 0}
            onPress={() =>
              void act(
                () => call((api) => api.newList(peerId, name.trim())),
                'List started. They see it with its first change.',
                "Couldn't start the list",
              ).then((ok) => {
                if (ok) setName('');
              })
            }
          />
        </View>
      )}
      {note && (
        <Text accessibilityRole="alert" style={{ color: t.text }}>
          {note}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 6, marginTop: 8 },
  heading: { fontSize: 15, fontWeight: '600' },
  row: { flexDirection: 'row', gap: 8, flexWrap: 'wrap', alignItems: 'center' },
  input: { borderWidth: 1, borderRadius: 10, paddingHorizontal: 10, paddingVertical: 8 },
});
