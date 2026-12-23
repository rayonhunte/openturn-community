#!/usr/bin/env bash
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$ROOT"
PYTHON="$ROOT/.venv/bin/python"
[ -x "$PYTHON" ] || { echo 'Missing Linux .venv; see README.md.' >&2; exit 1; }
[ -f dist/main.js ] || { echo 'Build the frontend first; see README.md.' >&2; exit 1; }
mkdir -p data
"$PYTHON" - <<'PY'
import socket
with socket.socket() as sock:
 if sock.connect_ex(('127.0.0.1',4317))==0:raise SystemExit('Port 4317 is already in use. Verify the existing process before starting another.')
PY
nohup "$PYTHON" -m uvicorn backend.app:create_app --factory --host 127.0.0.1 --port 4317 --no-proxy-headers >data/server-linux.log 2>&1 </dev/null &
PID=$!
"$PYTHON" - "$PID" "$ROOT" <<'PY'
import json,sys,time,urllib.request
from pathlib import Path
pid=int(sys.argv[1]);root=Path(sys.argv[2]);proc=Path('/proc')/str(pid)
ticks=(proc/'stat').read_text().rpartition(')')[2].split()[19]
(root/'data/server-linux-process.json').write_text(json.dumps({'pid':pid,'start_ticks':ticks,'root':str(root)}))
for attempt in range(40):
 try:
  with urllib.request.urlopen('http://127.0.0.1:4317/health',timeout=1) as response:
   if json.load(response).get('runtime')=='Python / FastAPI':
    print(f'OpenTurn running: http://127.0.0.1:4317 (Linux PID {pid})');break
 except OSError:time.sleep(0.2)
else:raise SystemExit('Startup health check failed. See data/server-linux.log.')
PY
