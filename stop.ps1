$ErrorActionPreference = 'Stop'
$recordPath = Join-Path $PSScriptRoot 'data\server-process.json'
if (!(Test-Path -LiteralPath $recordPath)) { Write-Output 'No OpenTurn process record. A foreground server can be stopped with Ctrl+C.'; exit 0 }
$record = Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
$process = Get-Process -Id $record.pid -ErrorAction SilentlyContinue
if (!$process) { Write-Output 'Recorded OpenTurn process has already stopped.'; exit 0 }
$recordedStart = ([datetime]$record.started).ToUniversalTime()
if ($process.Path -ne $record.executable -or $process.StartTime.ToUniversalTime().Ticks -ne $recordedStart.Ticks) { throw 'PID identity changed; refusing to stop an unrelated process.' }
# Windows venv python.exe is a redirector with a child interpreter. Stop its
# verified process tree, so the child cannot keep the loopback port occupied.
& "$env:SystemRoot\System32\taskkill.exe" /PID $record.pid /T /F | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Could not stop the recorded OpenTurn process tree.' }
Write-Output 'OpenTurn stopped. Local data is preserved.'
