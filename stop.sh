#!/usr/bin/env bash
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$ROOT"
"$ROOT/.venv/bin/python" - "$ROOT" <<'PY'
import json,os,signal,sys,time
from pathlib import Path
root=Path(sys.argv[1]);record_path=root/'data/server-linux-process.json'
if not record_path.is_file():raise SystemExit('No Linux OpenTurn process record; nothing stopped.')
record=json.loads(record_path.read_text());pid=int(record['pid']);proc=Path('/proc')/str(pid)
if not proc.exists():raise SystemExit('Recorded OpenTurn process has already stopped.')
ticks=(proc/'stat').read_text().rpartition(')')[2].split()[19]
args=(proc/'cmdline').read_bytes().split(b'\x00')
expected=str(root/'.venv/bin/python').encode()
if ticks!=record['start_ticks'] or args[:4]!=[expected,b'-m',b'uvicorn',b'backend.app:create_app'] or (proc/'cwd').resolve()!=root:
 raise SystemExit('Process identity changed; refusing to stop an unrelated process.')
os.kill(pid,signal.SIGTERM)
for _ in range(50):
 if not proc.exists() or (proc/'stat').read_text().rpartition(')')[2].split()[0]=='Z':break
 time.sleep(0.1)
else:raise SystemExit('Graceful stop is still pending; no force kill was attempted.')
print('OpenTurn stopped. Local data is preserved.')
PY
