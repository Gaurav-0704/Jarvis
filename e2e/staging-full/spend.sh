#!/usr/bin/env bash
# Read-only: staging's model spend for the current UTC day, from llm_usage.
# Needs the Railway CLI, logged in, with SSH access to the staging service.
# Prints one line: "calls <n> spend_usd <x>". Prints no secret.
set -euo pipefail
railway ssh -e "${RAILWAY_ENV:-staging}" -s "${RAILWAY_SERVICE:-faithful-truth}" -- python -c "
import os, psycopg
u = os.environ['JARVIS_DATABASE_URL']
for p in ('postgresql+psycopg://', 'postgresql+asyncpg://'):
    u = u.replace(p, 'postgresql://')
with psycopg.connect(u) as c:
    c.execute('set transaction read only')
    n, usd = c.execute(\"select count(*), coalesce(sum(coalesce(cost_usd, reserved_usd)), 0) from llm_usage where created_at >= date_trunc('day', now())\").fetchone()
    print('calls', n, 'spend_usd', usd)
" 2>/dev/null | grep '^calls'
