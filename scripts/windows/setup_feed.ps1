# hedge-scanner: Bybit/Binance option quotes from THIS computer (both venues block GitHub's US servers).
# Run once in PowerShell (no admin needed):
#   irm https://raw.githubusercontent.com/nazarus15/hedge-scanner/main/scripts/windows/setup_feed.ps1 | iex
# What it does: installs Git/Python if missing (winget), clones the repo to %LOCALAPPDATA%\hedge-scanner-feed,
# registers a hidden Task Scheduler job "hedge-scanner-feed" (every 10 min while you are logged in, also
# after wake/logon) that runs `python -m crypto_arb feed --push`: reads PUBLIC market data from Bybit and
# Binance and pushes it to the repo's `feed` branch with your own git login. No exchange keys, no orders.
# Remove:  Unregister-ScheduledTask hedge-scanner-feed -Confirm:$false; Remove-Item -Recurse "$env:LOCALAPPDATA\hedge-scanner-feed"

$ErrorActionPreference = "Stop"
$Repo = "https://github.com/nazarus15/hedge-scanner.git"
$Dir = Join-Path $env:LOCALAPPDATA "hedge-scanner-feed"
$Task = "hedge-scanner-feed"

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
}

function Test-Python {
    try { & py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" 2>$null; return $LASTEXITCODE -eq 0 }
    catch { return $false }
}

Write-Host "1/5 Git and Python 3.12+" -ForegroundColor Cyan
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    winget install -e --id Git.Git --silent --accept-source-agreements --accept-package-agreements
    Refresh-Path
}
if (-not (Test-Python)) {
    winget install -e --id Python.Python.3.12 --silent --accept-source-agreements --accept-package-agreements
    Refresh-Path
    if (-not (Test-Python)) { throw "Python 3.12+ not found after install: reopen PowerShell and run again" }
}

Write-Host "2/5 Code -> $Dir" -ForegroundColor Cyan
if (Test-Path (Join-Path $Dir ".git")) { git -C $Dir pull -q --ff-only }
else { git clone -q --depth 1 $Repo $Dir }

Write-Host "3/5 Python environment" -ForegroundColor Cyan
$Py = Join-Path $Dir ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { & py -3 -m venv (Join-Path $Dir ".venv") }
& $Py -m pip install -q --disable-pip-version-check -e $Dir
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

Write-Host "4/5 First run (a GitHub sign-in window may open once: sign in as the repo owner)" -ForegroundColor Cyan
Push-Location $Dir
try { & $Py -m crypto_arb feed --push; if ($LASTEXITCODE -ne 0) { throw "feed run failed: see the output above" } }
finally { Pop-Location }

Write-Host "5/5 Scheduled task '$Task' (every 10 min, hidden)" -ForegroundColor Cyan
# Launchers find their own folder (%~dp0 / ScriptFullName): no path is embedded, so a non-ASCII
# user name (Cyrillic C:\Users\name) cannot break the ASCII files.
$Cmd = Join-Path $Dir "run_feed.cmd"
@'
@echo off
cd /d "%~dp0"
git pull -q --ff-only >> feed.log 2>&1
".venv\Scripts\python.exe" -m crypto_arb feed --push >> feed.log 2>&1
for %%F in (feed.log) do if %%~zF GTR 2000000 del feed.log
'@ | Set-Content -Encoding ASCII $Cmd
$Vbs = Join-Path $Dir "run_feed_hidden.vbs"
@'
Set sh = CreateObject("WScript.Shell")
sh.Run """" & Replace(WScript.ScriptFullName, "run_feed_hidden.vbs", "run_feed.cmd") & """", 0, True
'@ | Set-Content -Encoding ASCII $Vbs

# Registered for the current user only, without admin: a logon trigger "for any user" needs admin
# (Access is denied), so the logon trigger names this user; if Windows still refuses, fall back to
# schtasks.exe with a plain 10-minute schedule (always allowed for one's own tasks).
$me = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "`"$Vbs`""
$every = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 10)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 9) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
$desc = "hedge-scanner: Bybit/Binance public quotes -> GitHub branch feed (read-only, no orders)"
$logon = New-ScheduledTaskTrigger -AtLogOn -User $me
function Try-Register($triggers) {
    try {
        Register-ScheduledTask -TaskName $Task -Action $action -Trigger $triggers -Settings $settings `
            -Principal $principal -Description $desc -Force -ErrorAction Stop | Out-Null
        return $true
    } catch { Write-Host "  Register-ScheduledTask: $($_.Exception.Message) - trying a simpler schedule"; return $false }
}
$ok = Try-Register @($every, $logon)
if (-not $ok) { $ok = Try-Register @($every) }
if (-not $ok) {
    $tr = if ($Vbs -match ' ') { "wscript.exe \`"$Vbs\`"" } else { "wscript.exe $Vbs" }
    schtasks.exe /Create /F /TN $Task /SC MINUTE /MO 10 /TR $tr | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "could not create the scheduled task (schtasks exit $LASTEXITCODE)" }
}
Get-ScheduledTask -TaskName $Task | Format-Table TaskName, State -AutoSize

Write-Host "Done. The feed updates every 10 min while this PC is on and you are logged in." -ForegroundColor Green
Write-Host "Log: $Dir\feed.log   Page: https://nazarus15.github.io/hedge-scanner/arb/"
