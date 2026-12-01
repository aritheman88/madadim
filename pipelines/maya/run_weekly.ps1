# Wrapper for the weekly Task Scheduler job "\madadim\madadim maya refresh" (madadim.net/maya).
# Runs weekly.py, writes a UTF-8 per-run log to maya\logs, prunes logs older than 90 days.
# Exit code is weekly.py's: 0 OK, 1 fetch mostly failed (nothing published), 2 git failed.

# -PythonExe: interpreter to use (register_tasks.ps1 passes it). Default: python on PATH.
param([string]$PythonExe = 'python')

$ErrorActionPreference = 'Continue'

$dir    = $PSScriptRoot            # the folder this script sits in
$py     = $PythonExe
$logDir = Join-Path $dir 'logs'

New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stamp  = '{0:yyyy-MM-dd_HH-mm-ss}' -f (Get-Date)
$log    = Join-Path $logDir "maya_refresh_$stamp.log"
$outTmp = Join-Path $logDir "maya_refresh_$stamp.out.tmp"
$errTmp = Join-Path $logDir "maya_refresh_$stamp.err.tmp"

$env:PYTHONIOENCODING = 'utf-8'
$p = Start-Process -FilePath $py -ArgumentList '-u', 'weekly.py' -WorkingDirectory $dir `
                   -NoNewWindow -Wait -PassThru `
                   -RedirectStandardOutput $outTmp -RedirectStandardError $errTmp
$rc = $p.ExitCode

$body = @(Get-Content -LiteralPath $outTmp -Encoding utf8 -ErrorAction SilentlyContinue)
$errs = @(Get-Content -LiteralPath $errTmp -Encoding utf8 -ErrorAction SilentlyContinue)
if ($errs.Count) { $body += ''; $body += '----- stderr -----'; $body += $errs }
,("[$stamp] weekly.py (exit $rc)") + $body | Set-Content -LiteralPath $log -Encoding utf8
Remove-Item -LiteralPath $outTmp, $errTmp -Force -ErrorAction SilentlyContinue

Get-ChildItem $logDir -Filter 'maya_refresh_*.log' -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-90) } |
    Remove-Item -Force -ErrorAction SilentlyContinue

exit $rc
