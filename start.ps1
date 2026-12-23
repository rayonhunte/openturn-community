$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$python = Join-Path $project '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) { throw 'Create .venv and install requirements first; see README.md.' }
if (!(Test-Path -LiteralPath (Join-Path $project 'dist\main.js'))) { throw 'Build the frontend first; see README.md.' }
$health = $null
try { $health = Invoke-RestMethod 'http://127.0.0.1:4317/health' -TimeoutSec 2 } catch { }
if ($health -and $health.runtime -eq 'Python / FastAPI') { Write-Output 'OpenTurn is already running: http://127.0.0.1:4317'; exit 0 }
if ($health) { throw 'Port 4317 is occupied by another service.' }
$process = Start-Process -FilePath $python -ArgumentList @('-m','uvicorn','backend.app:create_app','--factory','--host','127.0.0.1','--port','4317','--no-proxy-headers') -WorkingDirectory $project -WindowStyle Hidden -RedirectStandardOutput (Join-Path $project 'data\server.log') -RedirectStandardError (Join-Path $project 'data\server-error.log') -PassThru
@{pid=$process.Id; started=$process.StartTime.ToUniversalTime().ToString('o'); executable=$python} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $project 'data\server-process.json')
Write-Output "OpenTurn starting on http://127.0.0.1:4317 (PID $($process.Id)). Logs: data\server-error.log"
