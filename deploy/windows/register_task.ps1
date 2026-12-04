# Registers two Windows Task Scheduler tasks for hedge-scanner (read-only scanner, never places orders):
#   hedge-scanner-scan      daily at $ScanTime:   python -m hedge_scanner scan --notify
#   hedge-scanner-snapshot  every 15 minutes:     python -m hedge_scanner snapshot
# Usage (PowerShell, from the repo root):
#   powershell -ExecutionPolicy Bypass -File deploy\windows\register_task.ps1 [-RepoDir C:\path\hedge-scanner] [-ScanTime 08:00]
# Remove:  Unregister-ScheduledTask -TaskName hedge-scanner-scan,hedge-scanner-snapshot -Confirm:$false
# Secrets: put TELEGRAM_* / GOOGLE_* into .env in the repo root (loaded by the CLI via python-dotenv)
# or into user environment variables; this script never reads them.
param(
    [string]$RepoDir = (Resolve-Path "$PSScriptRoot\..\..").Path,
    [string]$ScanTime = "08:00",
    [int]$SnapshotMinutes = 15
)
$ErrorActionPreference = "Stop"

$python = Join-Path $RepoDir ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "Not found: $python. Create the venv first (docs/SETUP_WINDOWS.md)." }
New-Item -ItemType Directory -Force -Path (Join-Path $RepoDir "data") | Out-Null

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive

function Register-HedgeTask([string]$Name, [string]$Arguments, $Trigger) {
    $action = New-ScheduledTaskAction -Execute $python -Argument "-m hedge_scanner $Arguments" -WorkingDirectory $RepoDir
    Register-ScheduledTask -TaskName $Name -Action $action -Trigger $Trigger -Settings $settings `
        -Principal $principal -Description "hedge-scanner (read-only, no orders)" -Force | Out-Null
    Write-Host "Registered $Name -> python -m hedge_scanner $Arguments"
}

$daily = New-ScheduledTaskTrigger -Daily -At $ScanTime
Register-HedgeTask "hedge-scanner-scan" "scan --notify" $daily

$every = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $SnapshotMinutes)
Register-HedgeTask "hedge-scanner-snapshot" "snapshot" $every

Write-Host "Done. Check: Get-ScheduledTask hedge-scanner-* | Get-ScheduledTaskInfo"
