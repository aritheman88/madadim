# Wrapper for the weekly Task Scheduler job "\madadim\madadim trade refresh" (madadim.net/trade).
# Runs trade_refresh.py (fetch new CBS import months, export trade/data, commit + push what
# actually changed), writes a clean UTF-8 per-run log, prunes logs older than
# 90 days. Exit code is trade_refresh.py's own exit code so Task Scheduler's
# "Last Run Result" is meaningful:
#   0 = OK (with or without new data)
#   1 = download/export failed
#   2 = git commit/push failed

# -PythonExe: interpreter to use (register_tasks.ps1 passes it). Default: python on PATH.
param([string]$PythonExe = 'python')

$ErrorActionPreference = 'Continue'

$dir    = $PSScriptRoot            # the folder this script sits in
$py     = $PythonExe
$logDir = Join-Path $dir 'logs'

New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stamp   = '{0:yyyy-MM-dd_HH-mm-ss}' -f (Get-Date)
$log     = Join-Path $logDir "trade_refresh_$stamp.log"
$outTmp  = Join-Path $logDir "trade_refresh_$stamp.out.tmp"
$errTmp  = Join-Path $logDir "trade_refresh_$stamp.err.tmp"

# Start-Process with separate redirect files avoids PowerShell 5.1 wrapping the
# child's stderr lines as NativeCommandError records (which would also flip $?).
$p = Start-Process -FilePath $py `
                   -ArgumentList '-u', 'trade_refresh.py' `
                   -WorkingDirectory $dir `
                   -NoNewWindow -Wait -PassThru `
                   -RedirectStandardOutput $outTmp `
                   -RedirectStandardError  $errTmp
$rc = $p.ExitCode

$header = "[$stamp] $py -u trade_refresh.py  (exit $rc)"
$body   = @(Get-Content -LiteralPath $outTmp -ErrorAction SilentlyContinue)
$errs   = @(Get-Content -LiteralPath $errTmp -ErrorAction SilentlyContinue)
if ($errs.Count) { $body += ''; $body += '----- stderr -----'; $body += $errs }
,($header) + $body | Set-Content -LiteralPath $log -Encoding utf8
Remove-Item -LiteralPath $outTmp, $errTmp -Force -ErrorAction SilentlyContinue

Get-ChildItem $logDir -Filter 'trade_refresh_*.log' -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-90) } |
    Remove-Item -Force -ErrorAction SilentlyContinue

exit $rc
