#!/usr/bin/env bash
# End-to-end check of the laptop host (#136, #139, #148), with throwaway
# secrets in a temp dir and its own Compose project, so it never touches the
# real stack. Run in WSL (needs docker; age runs in a test container):
#   JARVIS_IMAGE=jarvis-core:laptop bash infra/laptop/test-laptop-stack.sh
#
# 1. init-secrets: files exist, mode 0400, right owners.
# 2. up: migrate as the owner, core as jarvis_app (REQUIRE_APP_ROLE), /health.
# 3. Listeners: the core is published on 127.0.0.1 only; the db not at all.
# 4. Data: one owner, audit entries, a sealed people card, a signed checkpoint.
# 5. backup.sh, then wipe every volume.
# 6. restore.sh into the fresh stack: the audit check passes, counts match,
#    the sealed card decrypts, the core starts again as jarvis_app.
# 7. Controls: restore over a non-empty database is refused; a wrong-key
#    identity can't decrypt; the core refuses to start as the owner role.
set -euo pipefail
cd "$(dirname "$0")"

IMAGE=${JARVIS_IMAGE:-jarvis-core:laptop}
PROJECT=jarvis-laptop-test
PORT=18800
NET=172.30.48  # its own subnet, so it runs next to a live stack
TMP=$(mktemp -d)
AGE_IMAGE=jarvis-age-test:local
SS_IMAGE=jarvis-ss-test:local
# alpine:3.21, pinned by digest; age from Alpine's signed package repository.
ALPINE=alpine@sha256:bc21487101ae47172509130ee1092cc273a831968d64b617776d1f69c81e42ab

export JARVIS_IMAGE=$IMAGE JARVIS_SECRETS_DIR=$TMP/secrets JARVIS_ENV_FILE=$TMP/laptop.env
# Its own backup folder and lock too, never the real ~/.jarvis ones: the
# core mounts the backup folder, and Docker would create a missing
# ~/.jarvis/backups as root (on a CI runner the lock beside it then can't be
# written); on the laptop, a live backup keeps its lock and its folder.
export JARVIS_BACKUP_DIR=$TMP/backups JARVIS_BACKUP_LOCK=$TMP/backup.lock
mkdir -p "$JARVIS_BACKUP_DIR"
export JARVIS_COMPOSE_ARGS="-p $PROJECT"
# Its own backup lock, not the live one in ~/.jarvis (Phase 6, #150).
export JARVIS_BACKUP_LOCK=$TMP/backup.lock
export AGE="docker run --rm -i -v $TMP:$TMP $AGE_IMAGE age"
COMPOSE=(docker compose -f compose.yaml --env-file "$JARVIS_ENV_FILE" -p "$PROJECT")
pass=0
ok() { pass=$((pass + 1)); echo "ok $pass - $*"; }
fail() {
  echo "FAIL - $*" >&2
  "${COMPOSE[@]}" logs --no-color --tail 40 core migrate >&2 2>&1 || true
  exit 1
}
healthy() {
  for _ in $(seq 60); do
    curl -fsS "http://127.0.0.1:$PORT/health" 2>/dev/null | grep -q '"status":"ok"' && return 0
    sleep 1
  done
  return 1
}
cleanup() {
  docker run --rm --user 0 -v "$TMP:/t" --entrypoint rm "$IMAGE" -f /t/owner_url >/dev/null 2>&1 || true
  "${COMPOSE[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  docker run --rm --user 0 -v "$TMP:/t" --entrypoint rm "$IMAGE" -rf /t/secrets >/dev/null 2>&1 || true
  rm -rf "$TMP"
}
trap cleanup EXIT

docker image inspect "$IMAGE" >/dev/null || fail "build $IMAGE first"
printf 'FROM %s\nRUN apk add --no-cache age\n' "$ALPINE" | docker build -q -t "$AGE_IMAGE" - >/dev/null
# ss (iproute2), to list listeners inside each container's network namespace.
printf 'FROM %s\nRUN apk add --no-cache iproute2-ss\n' "$ALPINE" | docker build -q -t "$SS_IMAGE" - >/dev/null
command -v ss >/dev/null || fail "ss (iproute2) is needed on the host"
# TCP and UDP listeners as "proto address:port" (ss -ltun, rule 13).
listening() { ss -ltunH | awk '{print $1" "$5}' | sort -u; }
host_before=$(listening)  # the host's listeners before this stack starts
cat >"$JARVIS_ENV_FILE" <<EOF
JARVIS_RP_ID=laptop.test.ts.net
JARVIS_ALLOWED_ORIGINS=["https://laptop.test.ts.net"]
JARVIS_VAPID_SUBJECT=https://laptop.test.ts.net
JARVIS_SECRETS_DIR=$TMP/secrets
JARVIS_CORE_PORT=$PORT
JARVIS_TAILNET_PREFIX=$NET
EOF

# 1. secrets
bash init-secrets.sh </dev/null >/dev/null
modes=$(docker run --rm --user 0 -v "$TMP/secrets:/s:ro" --entrypoint sh "$IMAGE" -c \
  'for f in /s/*; do stat -c "%n %a %u" "$f"; done')
echo "$modes" | grep -v " 400 " && fail "a secret file isn't 0400"
echo "$modes" | grep -q "/s/postgres_password 400 999" || fail "postgres_password owner"
[ "$(echo "$modes" | grep -c " 400 10001")" = 13 ] || fail "core secret owners"
ok "13 secret files, 0400, owned by 10001 (postgres_password by 999)"
sums() { docker run --rm --user 0 -v "$TMP/secrets:/s:ro" --entrypoint sh "$IMAGE" -c 'sha256sum /s/*'; }
first=$(sums)
bash init-secrets.sh </dev/null >/dev/null
[ "$(sums)" = "$first" ] || fail "rerun replaced a key"
# set-secret.sh: fills a typed secret (hidden input, here from stdin), keeps
# owner, mode and inode (a rename leaves Docker Desktop's bind mount stale,
# #605), refuses a malformed value and refuses keyrings.
inode() { docker run --rm --user 0 -v "$TMP/secrets:/s:ro" --entrypoint stat "$IMAGE" -c %i "/s/$1"; }
g_inode=$(inode google_client_secret)
printf 'test-google-secret-value-123456\n' | bash set-secret.sh google_client_secret >/dev/null 2>&1 \
  || fail "set-secret refused a valid Google secret"
g=$(docker run --rm --user 0 -v "$TMP/secrets:/s:ro" --entrypoint sh "$IMAGE" -c \
  'stat -c "%a %u" /s/google_client_secret; wc -c < /s/google_client_secret')
[ "$g" = "$(printf '400 10001\n31')" ] || fail "set-secret wrote: $g"
[ "$(inode google_client_secret)" = "$g_inode" ] || fail "set-secret replaced the file (new inode)"
printf 'not a key\n' | bash set-secret.sh anthropic_api_key >/dev/null 2>&1 \
  && fail "set-secret accepted a malformed API key"
printf 'too-short\n' | bash set-secret.sh twilio_api_key_secret >/dev/null 2>&1 \
  && fail "set-secret accepted a malformed Twilio secret"
printf 'k1:xxx\n' | bash set-secret.sh encryption_keys >/dev/null 2>&1 \
  && fail "set-secret replaced a keyring"
[ "$(sums | grep encryption_keys)" = "$(echo "$first" | grep encryption_keys)" ] \
  || fail "the keyring changed"
printf '\n' | bash set-secret.sh google_client_secret >/dev/null 2>&1  # back to off
ok "rerunning init-secrets keeps every file; set-secret fills a typed secret and refuses keyrings and malformed values"

# 2. up
"${COMPOSE[@]}" up -d --wait --wait-timeout 180 core >/dev/null 2>&1
healthy || fail "health"
ok "stack up; /health ok"
role=$("${COMPOSE[@]}" exec -T db psql -U jarvis -d jarvis -tAc \
  "SELECT usename FROM pg_stat_activity WHERE datname = 'jarvis' AND usename <> 'jarvis' LIMIT 1")
[ "$role" = jarvis_app ] || fail "core connects as '$role', expected jarvis_app"
ok "core connects as jarvis_app"

# 2a. set-secret with the core running (#605): emptying the bootstrap token
# keeps the inode, recreates the core by itself, and the new core reads the
# empty file. A plain restart then works too (the mount isn't stale).
b_inode=$(inode bootstrap_token)
out=$(printf '\n' | bash set-secret.sh bootstrap_token 2>/dev/null) || fail "set-secret with the core running"
echo "$out" | grep -q "recreated the core" || fail "set-secret didn't recreate the core: $out"
[ "$(inode bootstrap_token)" = "$b_inode" ] || fail "set-secret replaced bootstrap_token (new inode)"
healthy || fail "health after set-secret"
n=$("${COMPOSE[@]}" exec -T core sh -c 'wc -c < /run/secrets/bootstrap_token') || fail "core can't read bootstrap_token"
[ "$n" = 0 ] || fail "the core still reads a $n-byte bootstrap_token"
"${COMPOSE[@]}" restart core >/dev/null 2>&1 || fail "restart core after set-secret"
healthy || fail "health after restart"
ok "set-secret keeps the inode and recreates a running core, which reads the new value"

# 3. listeners
core_ports=$(docker port "$PROJECT-core-1")
[ "$core_ports" = "8000/tcp -> 127.0.0.1:$PORT" ] || fail "core published as: $core_ports"
[ -z "$(docker port "$PROJECT-db-1")" ] || fail "db is published"
ok "core published on 127.0.0.1:$PORT only; db not published"

# 3d. ss -ltun, TCP and UDP (rule 13, the laptop profile). On the host, every
# listener the stack added is on loopback, and the published port is among
# them (a positive control). Inside each container, a listener is either on
# loopback (Docker's DNS on 127.0.0.11 included) or the service's own TCP
# port on the stack's internal networks, which 3 shows aren't published
# beyond 127.0.0.1: the core's 8000, the db's 5432. Each container's own
# port must be seen too, so a failing or empty ss can't pass.
host_after=$(listening)
new=$(comm -13 <(echo "$host_before") <(echo "$host_after"))
public=$(echo "$new" | grep -v -e '^$' -e ' 127\.' -e ' \[::1\]:' || true)
[ -z "$public" ] || fail "the stack added non-loopback host listeners: $public"
if echo "$host_after" | grep -qx "tcp 127\.0\.0\.1:$PORT"; then
  host_note="the host's new listeners are loopback only, 127.0.0.1:$PORT among them"
else
  # Docker Desktop (WSL) or userland-proxy off: the published port has no
  # listener this host's ss can see. Step 3 checked the publication itself.
  echo "SKIP - host listeners: 127.0.0.1:$PORT is not visible to ss on this host (Docker Desktop, or userland-proxy off); 3 checked the published address"
  host_note="host half skipped"
fi
inside() { # container service-port
  local out
  out=$(docker run --rm --network "container:$1" "$SS_IMAGE" ss -ltunH) || fail "ss failed in $1"
  out=$(echo "$out" | awk '{print $1" "$5}' | sort -u)
  [ -n "$out" ] || fail "ss saw no listener in $1"
  echo "$out" | grep -qE "^tcp (0\.0\.0\.0|\[::\]|\*):$2\$" || fail "$1 doesn't listen on its own port $2: $out"
  other=$(echo "$out" | grep -v -e ' 127\.' -e ' \[::1\]:' -E -e "^tcp (0\.0\.0\.0|\[::\]|\*):$2\$" || true)
  [ -z "$other" ] || fail "$1 listens beyond loopback and its port $2: $other"
}
for c in core:8000 db:5432; do
  inside "$PROJECT-${c%%:*}-1" "${c##*:}"
done
ok "ss -ltun: $host_note; core and db listen (TCP and UDP) only on loopback and their own port"

# 3a. the sidecar refuses a prefix that disagrees with serve.json (it never
# reaches containerboot, so nothing contacts Tailscale). This stack's own
# prefix ($NET) differs from serve.json's: refused. Control: check-only with
# the default prefix passes.
tout=$("${COMPOSE[@]}" run --rm --no-deps tailscale 2>&1) && fail "sidecar started with a mismatched prefix"
echo "$tout" | grep -q "refusing to start" || { echo "$tout" | tail -3 >&2; fail "sidecar refused for another reason"; }
"${COMPOSE[@]}" run --rm --no-deps -e JARVIS_TAILNET_PREFIX=172.30.47 -e TS_CHECK_ONLY=1 tailscale \
  2>&1 | grep -q "serve config matches" || fail "control: sidecar check with the default prefix"
ok "sidecar refuses a prefix that disagrees with serve.json (control: default prefix matches)"

# 3c. the redaction sidecar (#155, ADR 0033), when the model was fetched:
# the core redacts through it with the token; without it, 401; no port is
# published; and the sidecar can't reach the internet.
MODELS=${JARVIS_MODELS_DIR:-$HOME/.jarvis/models}
if [ -f "$MODELS/gliner-pii-edge/onnx/model_quint8.onnx" ]; then
  export JARVIS_MODELS_DIR=$MODELS
  "${COMPOSE[@]}" up -d --wait --wait-timeout 180 redactor >/dev/null 2>&1 || fail "redactor did not become healthy"
  probe_redact='
import http.client, json, pathlib, sys
token = pathlib.Path("/run/secrets/redactor_token").read_text().strip()
def call(auth):
    c = http.client.HTTPConnection("redactor", 8080, timeout=10)
    h = {"Content-Type": "application/json"}
    if auth:
        h["Authorization"] = "Bearer " + token
    c.request("POST", "/redact", body=json.dumps({"texts": ["Her place is 14 Willow Lane, Springfield."], "scope": "stack-test"}), headers=h)
    r = c.getresponse()
    return r.status, r.read().decode()
print(call(False)[0])
status, body = call(True)
print(status, "Willow Lane" not in body, "MODEL_STREET_ADDRESS" in body)
'
rout=$("${COMPOSE[@]}" exec -T core python -c "$probe_redact")
[ "$(echo "$rout" | head -n 1)" = 401 ] || fail "redactor answered without the token: $rout"
[ "$(echo "$rout" | tail -n 1)" = "200 True True" ] || fail "redactor didn't redact the address: $rout"
[ -z "$(docker port "$PROJECT-redactor-1")" ] || fail "redactor has a published port"
if "${COMPOSE[@]}" exec -T redactor python -c 'import socket; socket.create_connection(("1.1.1.1", 443), timeout=3)' >/dev/null 2>&1; then
  fail "the redactor reached the internet"
fi
inside "$PROJECT-redactor-1" 8080
ok "redactor: redacts for the core with the token, 401 without, no port, no route out, listens only on loopback and 8080"
else
  echo "skip - redactor checks: model not fetched (bash infra/redactor/fetch-model.sh)"
fi

# 3d. the embedding sidecar (Phase 13.1b, ADR 0046), when the model was
# fetched: the core embeds through it with the token (its own client); without
# it, 401; no port is published; the sidecar can't reach the internet; it
# listens only on loopback and 8080.
if [ -f "$MODELS/embedder/e5-small/onnx/model_qint8_avx512_vnni.onnx" ]; then
  export JARVIS_MODELS_DIR=$MODELS
  "${COMPOSE[@]}" up -d --wait --wait-timeout 180 embedder >/dev/null 2>&1 || fail "embedder did not become healthy"
  probe_embed='
import http.client, json
from jarvis_core.settings import get_settings
from jarvis_core.memory.embedder_client import EmbedderClient
c = http.client.HTTPConnection("embedder", 8080, timeout=10)
c.request("POST", "/embed", body=json.dumps({"texts": ["hello"]}), headers={"Content-Type": "application/json"})
print(c.getresponse().status)
s = get_settings()  # the compose settings: URL and the token file
client = EmbedderClient(s.embedder_url, s.embedder_token.get_secret_value())
v = client.embed(["I live in Jaipur these days."])
print(v.shape[0], v.shape[1], client.model.startswith("multilingual-e5-small@"), round(float((v[0] ** 2).sum()), 3))
'
eout=$("${COMPOSE[@]}" exec -T core python -c "$probe_embed")
[ "$(echo "$eout" | head -n 1)" = 401 ] || fail "embedder answered without the token: $eout"
[ "$(echo "$eout" | tail -n 1)" = "1 384 True 1.0" ] || fail "the core couldn't embed through the sidecar: $eout"
[ -z "$(docker port "$PROJECT-embedder-1")" ] || fail "embedder has a published port"
if "${COMPOSE[@]}" exec -T embedder python -c 'import socket; socket.create_connection(("1.1.1.1", 443), timeout=3)' >/dev/null 2>&1; then
  fail "the embedder reached the internet"
fi
inside "$PROJECT-embedder-1" 8080
ok "embedder: embeds for the core with the token, 401 without, no port, no route out, listens only on loopback and 8080"
else
  echo "skip - embedder checks: model not fetched (bash infra/embedder/fetch-models.sh)"
fi

# 3b. per-device rate limits through the tailnet sidecar (#201). The sidecar
# isn't started here (it would contact Tailscale); a stand-in container takes
# its fixed address and sends what `tailscale serve` sends: X-Forwarded-For
# set to the device's tailnet address. Recovery allows 5 tries per 15 min.
probe='
import sys, urllib.request, urllib.error
xff, n, core = sys.argv[1], int(sys.argv[2]), sys.argv[3]
codes = []
for _ in range(n):
    req = urllib.request.Request(f"http://{core}:8000/auth/recover/options",
                                 data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json",
                                          "X-Forwarded-For": xff})
    try:
        codes.append(urllib.request.urlopen(req, timeout=10).status)
    except urllib.error.HTTPError as e:
        codes.append(e.code)
print(" ".join(map(str, codes)))
'
as_proxy() { # address xff count
  docker run --rm --network "${PROJECT}_tailnet" --ip "$1" --entrypoint python "$IMAGE" -c "$probe" "$2" "$3" "$NET.3"
}
flood=$(as_proxy $NET.2 100.101.1.66 6)
[ "${flood##* }" = 429 ] || fail "the flooding device was not limited: $flood"
other=$(as_proxy $NET.2 100.101.1.7 1)
[ "$other" != 429 ] || fail "another device was locked out by the flood"
ok "per-device limits: the flooding device gets 429, another device still gets in ($other)"
# Control: the same header from any other address is ignored (keyed by peer).
# .5: free on the /29 (.2 phone node, .3 core, .4 federation node: trusted).
spoof=$(as_proxy $NET.5 100.101.1.8 6)
[ "${spoof##* }" = 429 ] || fail "untrusted sender not limited by its own address: $spoof"
fresh=$(as_proxy $NET.2 100.101.1.8 1)
[ "$fresh" != 429 ] || fail "a header from an untrusted sender was believed"
ok "control: X-Forwarded-For from an untrusted address is ignored"

# 4. data
seed='
import uuid
from datetime import UTC, datetime
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from jarvis_core import audit, audit_checkpoint
from jarvis_core.db import sealed
from jarvis_core.db.models import Person, User
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref
s = Settings()
audit.configure(s.audit_keyring())
sealed.configure(s.keyring(), s.name_hash_keyring())
f = sessionmaker(create_engine(s.sqlalchemy_url()))
uid = uuid.uuid4()
with f() as db, db.begin():
    db.add(User(id=uid, owner_id=uid, display_name="Owner"))
    db.flush()
    db.add(Person(owner_id=uid, name="Restore Marker", name_hash=sealed.name_hash(uid, "Restore Marker")))
    for _ in range(3):
        audit.append(db, owner_id=uid, actor="system", action="test.entry", target=Ref.of("user", uid))
res = audit_checkpoint.run(f, path=Path(s.audit_checkpoint_path), alert=lambda db, o: None)
assert all(not r.problems for r in res), res
print(uid)
'
owner=$("${COMPOSE[@]}" exec -T core python -c "$seed" | tail -n 1)
count_sql="SELECT (SELECT count(*) FROM audit_log)||'/'||(SELECT count(*) FROM people)||'/'||(SELECT count(*) FROM audit_checkpoints)"
before=$("${COMPOSE[@]}" exec -T db psql -U jarvis -d jarvis -tAc "$count_sql")
ok "seeded owner $owner (audit/people/checkpoints: $before)"

# 5. backup, then wipe
"${COMPOSE[@]}" exec -T db psql -U jarvis -d jarvis -tAc "SELECT name FROM people LIMIT 1" | grep -q '^v1:' \
  || fail "people.name isn't sealed at rest"
docker run --rm -v "$TMP:$TMP" "$AGE_IMAGE" age-keygen -o "$TMP/age.key" 2>/dev/null
recipient=$(docker run --rm -v "$TMP:$TMP" "$AGE_IMAGE" age-keygen -y "$TMP/age.key")
mkdir -p "$TMP/backups"
JARVIS_BACKUP_DIR=$TMP/backups JARVIS_BACKUP_RECIPIENT=$recipient bash backup.sh >/dev/null
base=$(ls "$TMP"/backups/*.dump.age | sed 's/\.dump\.age$//')
grep -qa "Restore Marker" "$base.dump.age" && fail "plaintext in the encrypted dump"
head -c 21 "$base.dump.age" | grep -q "age-encryption.org/v1" || fail "dump isn't age-encrypted"
ok "backup written and encrypted (no marker text in it)"
"${COMPOSE[@]}" down -v >/dev/null
ok "volumes wiped"

# 7a. a wrong key can't decrypt, and nothing is restored
docker run --rm -v "$TMP:$TMP" "$AGE_IMAGE" age-keygen -o "$TMP/wrong.key" 2>/dev/null
wout=$(bash restore.sh "$base" "$TMP/wrong.key" 2>&1) && fail "restored with the wrong key"
echo "$wout" | grep -qi "no identity matched" || { echo "$wout" | tail -5 >&2; fail "wrong key: not an age decryption error"; }
left=$("${COMPOSE[@]}" exec -T db psql -U jarvis -d jarvis -tAc \
  "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
[ "$left" = 0 ] || fail "wrong key left $left tables behind"
"${COMPOSE[@]}" down -v >/dev/null 2>&1
ok "control: the wrong age key restores nothing (age refused it; database still empty)"

# 6. restore
rout=$(bash restore.sh "$base" "$TMP/age.key" 2>&1 || true)
echo "$rout" | grep -q "^$owner ok$" || { echo "$rout" | grep -v "^ Container|^ Volume|^ Network" | tail -25 >&2; fail "audit check after restore"; }
after=$("${COMPOSE[@]}" exec -T db psql -U jarvis -d jarvis -tAc "$count_sql")
[ "$after" = "$before" ] || fail "counts $after != $before"
ok "restored: audit check ok for $owner, counts match ($after)"
name=$("${COMPOSE[@]}" run --rm -T --no-deps core python -c '
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from jarvis_core.db import sealed
from jarvis_core.db.models import Person
from jarvis_core.settings import Settings
s = Settings(); sealed.configure(s.keyring(), s.name_hash_keyring())
with Session(create_engine(s.sqlalchemy_url())) as db:
    print(db.scalars(select(Person)).first().name)
' | tail -n 1)
[ "$name" = "Restore Marker" ] || fail "sealed card after restore: '$name'"
ok "the sealed card decrypts with the same keyring after restore"
"${COMPOSE[@]}" up -d --wait --wait-timeout 180 core >/dev/null 2>&1
healthy || fail "health after restore"
ok "core starts again after restore"

# 8. laptop profile. The probes run in one-off core containers with the
# core stopped: it holds its fixed tailnet address, and its job worker must
# not run the jobs the brief probe counts.
"${COMPOSE[@]}" stop redactor core >/dev/null 2>&1
[ -z "$("${COMPOSE[@]}" ps -q redactor core)" ] || fail "redactor or core still running"
probe_core() { # name code [args]: sets $result, or fails with the probe's output
  local name=$1 out
  shift
  out=$("${COMPOSE[@]}" run --rm -T --no-deps core python -c "$@" 2>&1) \
    || { echo "$out" | tail -n 25 >&2; fail "the $name probe crashed"; }
  result=$(echo "$out" | sed -n "s/^RESULT //p" | tail -n 1)
  [ -n "$result" ] || { echo "$out" | tail -n 25 >&2; fail "the $name probe printed no result"; }
}

# 8a. the redaction model is down: the gateway the app builds refuses every
# model call (fail closed) before anything reaches the provider. The
# provider is a recorder (no key, nothing leaves); the redactor's address
# answers nothing. Control: the same gateway with a working second layer
# reaches the provider, so the refusal is the redactor's.
probe_fail_closed='
import asyncio, sys, uuid
from pydantic import SecretStr
from jarvis_core.db.engine import make_engine, make_session_factory
from jarvis_agents.gateway import Message, ModelRequest, ProviderError, RedactionUnavailableError
from jarvis_agents.roles import Role
from jarvis_core.llm.spend import build_gateway
from jarvis_core.settings import Settings
s = Settings()
assert s.require_redactor and s.redactor_url is not None, "the laptop requires the redactor"
s = s.model_copy(update={"anthropic_api_key": SecretStr("stack-test-not-a-key")})
gw = build_gateway(s, make_session_factory(make_engine(s.sqlalchemy_url())))
sent = []
class Recorder:
    async def complete(self, call):
        sent.append(call)
        raise ProviderError("the stack test calls no model", may_be_billed=False)
gw._provider = Recorder()
class Working:  # the control: a second layer that answers
    async def redact(self, texts, *, scope):
        return [(t.replace("14 Willow Lane", "[ADDRESS]"), ["MODEL_STREET_ADDRESS"]) for t in texts]
text = "Her place is 14 Willow Lane, Springfield."
def call():
    req = ModelRequest(owner_id=uuid.UUID(sys.argv[1]), role=Role.ROUTER, system="stack test",
                       messages=[Message(role="user", content=text)])
    try:
        asyncio.run(gw.complete(req))
        return "answered"
    except RedactionUnavailableError:
        return "refused"
    except Exception as exc:
        return "error:" + type(exc).__name__
down = call()
leaked = sum(text in m.content for c in sent for m in c.messages)
reached_down = len(sent)
gw._second_layer = Working()
up = call()
leaked += sum(text in m.content for c in sent for m in c.messages)
print("RESULT", down, reached_down, up, len(sent), leaked)
'
probe_core fail-closed "$probe_fail_closed" "$owner"
fout=$result
[ "$fout" = "refused 0 error:ProviderError 1 0" ] || fail "redactor down: expected a refusal before the provider, got: $fout"
ok "redaction model stopped: model calls fail closed, nothing reaches the provider (control: a working layer reaches it, redacted)"

# 8b. the laptop slept through the 07:30 morning brief and woke at 09:40:
# the scheduler's catch-up runs it exactly once, across repeated and
# concurrent passes after the clock jump. Control: woken after 12:00, the
# day's brief is dropped (daily.py's grace window).
probe_brief='
import threading, uuid
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
from sqlalchemy import select, update
from jarvis_core.db.engine import make_engine, make_session_factory
from jarvis_core import audit, daily
from jarvis_core.db import sealed
from jarvis_core.db.models import Job, Message, User, UserSettings
from jarvis_core.settings import Settings
s = Settings()
audit.configure(s.audit_keyring())
sealed.configure(s.keyring(), s.name_hash_keyring())
f = make_session_factory(make_engine(s.sqlalchemy_url()))
zone = "America/New_York"
uid = uuid.uuid4()
with f() as db, db.begin():
    db.add(User(id=uid, owner_id=uid, display_name="Sleeper"))
    db.flush()
    db.add(UserSettings(owner_id=uid, kill_switch=False, time_zone=zone))
day, next_day = date(2031, 3, 4), date(2031, 3, 5)
def at(d, h, m):
    return datetime.combine(d, time(h, m), tzinfo=ZoneInfo(zone))
def jobs(d):
    with f() as db:
        return db.execute(select(Job.status).where(Job.owner_id == uid, Job.kind == "morning_brief", Job.key == d.isoformat())).scalars().all()
def posted():
    with f() as db:
        bodies = [m.body for m in db.scalars(select(Message).where(Message.owner_id == uid))]  # sealed: opened on load
        return sum(b == daily.NOTHING_TODAY or b.startswith("Morning brief") for b in bodies)
daily.tick(f, None, s, at(day, 6, 50))  # the last pass before the lid closed
before = len(jobs(day))
daily.tick(f, None, s, at(day, 9, 40))  # wake: the clock jumped
both = [threading.Thread(target=daily.tick, args=(f, None, s, at(day, 9, 41))) for _ in range(2)]
for t in both: t.start()
for t in both: t.join()
daily.tick(f, None, s, at(day, 11, 59))
done = jobs(day)
daily.tick(f, None, s, at(next_day, 12, 5))  # control: woken after the window
with f() as db, db.begin():
    db.execute(update(UserSettings).where(UserSettings.owner_id == uid).values(kill_switch=True))
print("RESULT", before, len(done), ",".join(done), posted(), len(jobs(next_day)))
'
probe_core missed-brief "$probe_brief"
brout=$result
[ "$brout" = "0 1 done 1 0" ] || fail "missed morning brief: expected it once after the clock jump, got: $brout"
ok "missed morning brief after sleep: the catch-up runs it exactly once (control: woken after 12:00, none)"
"${COMPOSE[@]}" up -d --wait --wait-timeout 180 core >/dev/null 2>&1
healthy || fail "health after the laptop-profile probes"

# 7b. restore over data is refused
bout=$(bash restore.sh "$base" "$TMP/age.key" 2>&1) && fail "restore over a live database"
echo "$bout" | grep -q "refusing: the database already has" || fail "7b failed for another reason"
ok "control: restore refuses a database that has tables"

# 7c. the core refuses the owner role. The owner URL goes in as a 0400 file
# owned by the service user, never on a command line.
# The running core holds its fixed tailnet address, so a one-off core
# container needs it stopped first.
"${COMPOSE[@]}" stop core >/dev/null 2>&1
docker run --rm --user 0 -v "$TMP:/t" --entrypoint sh "$IMAGE" -c \
  'cp /t/secrets/migration_database_url /t/owner_url && chown 10001:10001 /t/owner_url && chmod 0400 /t/owner_url'
out=$("${COMPOSE[@]}" run --rm -T --no-deps -v "$TMP/owner_url:/run/secrets/owner_url:ro" \
  -e JARVIS_DATABASE_URL_FILE=/run/secrets/owner_url core \
  python -c 'from jarvis_core.app import create_app; create_app()' 2>&1 || true)
echo "$out" | grep -q "the app's database role is a superuser" \
  || fail "core started as the database owner"
ok "control: the core refuses to start as the owner role"

# 7d. wiping only the database and restoring an older backup must not replace
# the newer signed checkpoints in their own volume.
"${COMPOSE[@]}" down >/dev/null 2>&1
docker volume rm "${PROJECT}_db-data" >/dev/null
dout=$(bash restore.sh "$base" "$TMP/age.key" 2>&1) && fail "restore replaced the live checkpoint file"
echo "$dout" | grep -q "refusing: the audit-checkpoints volume already holds" || fail "7d failed for another reason"
ok "control: restore refuses to overwrite a live checkpoint file"
echo "all $pass checks passed"
