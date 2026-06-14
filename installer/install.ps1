# install.ps1 - one-time setup on Bahareh's laptop. Run in an ELEVATED PowerShell.
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $repo
Write-Host "Repo: $repo"

# 0. Require elevation UP FRONT. Both Register-ScheduledTask (writes the system task store at
#    C:\Windows\System32\Tasks) and powercfg /change (edits the active power scheme) are
#    admin-only. Without this guard the script gets halfway - pip install, selftest - then
#    Register-ScheduledTask fails with a non-terminating "Access is denied" CimException that
#    $ErrorActionPreference does NOT convert to a stop, so a false "registered" message prints
#    and Start-ScheduledTask then can't find the task. Fail clearly instead.
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()
           ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
  throw "install.ps1 must run ELEVATED. Close this window, right-click PowerShell -> 'Run as administrator', then: cd '$repo'; .\installer\install.ps1"
}

# 1. Prerequisites (Python + Chrome) via winget if missing.
#    winget does NOT refresh the current shell's PATH, so re-read it after each install,
#    and fail loudly (don't silently abort mid-script) if python still isn't visible.
function Refresh-Path {
  $env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
              [Environment]::GetEnvironmentVariable("Path","User")
}
function Need($cmd) { return -not (Get-Command $cmd -ErrorAction SilentlyContinue) }
if (Need python) {
  Write-Host "Installing Python..."
  winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
  Refresh-Path
}
if (Need python) {
  throw "Python was installed but isn't on PATH in this shell. Close this window, open a NEW elevated PowerShell, and re-run install.ps1."
}
$chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe"
if (-not (Test-Path $chrome)) {
  Write-Host "Installing Google Chrome..."
  winget install -e --id Google.Chrome --accept-source-agreements --accept-package-agreements
  Refresh-Path
}
if (-not (Test-Path $chrome)) {
  throw "Google Chrome not found at $chrome after install. Install Chrome, then re-run install.ps1."
}

# 2. Secrets/config must already exist (never created here, never in git)
foreach ($f in @("config.toml", ".env")) {
  if (-not (Test-Path (Join-Path $repo $f))) { throw "Missing $f in $repo - place it before installing." }
}

# 3. Python deps
python -m pip install --upgrade pip
python -m pip install -e .

# 4. Meta token / config self-check (no submit)
python -m leadsubmitter selftest config.toml
if ($LASTEXITCODE -ne 0) { throw "selftest failed - fix config/.env before continuing." }

# 5. Task Scheduler job: auto-start at logon, restart on crash, never time out.
#    Launch via wscript + run_hidden.vbs (NOT run.bat directly) so there is NO visible console
#    window for a non-technical operator to accidentally close. wscript waits on the daemon and
#    propagates its exit code, so restart-on-crash still works. Chrome is already off-screen,
#    so with the console hidden the operator sees nothing but the Status window.
$action  = New-ScheduledTaskAction -Execute "wscript.exe" `
  -Argument "`"$repo\installer\run_hidden.vbs`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -DontStopOnIdleEnd -ExecutionTimeLimit ([TimeSpan]::Zero) `
  -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
# -RunLevel Limited (normal user): headful Chrome needs the interactive desktop SESSION,
# not admin. Highest can spawn a separately-rendered elevated session - wrong for our case.
Register-ScheduledTask -TaskName "LeadSubmitter" -Action $action -Trigger $trigger `
  -Settings $settings -RunLevel Limited -Force -ErrorAction Stop | Out-Null
# Verify it actually landed: Register-ScheduledTask can emit a non-terminating CimException
# (e.g. group policy / antivirus blocking the task store), so don't trust the call returning.
if (-not (Get-ScheduledTask -TaskName "LeadSubmitter" -ErrorAction SilentlyContinue)) {
  throw "Register-ScheduledTask did not create the 'LeadSubmitter' task (no task found afterward). Re-run elevated; if it persists, a group policy or antivirus is blocking Task Scheduler."
}
Write-Host "Scheduled task 'LeadSubmitter' registered (starts at logon, restarts on crash)."

# 6. Power (on AC): never sleep, screen-off allowed (harmless for headful Chrome), disk never off,
#    lid close = do nothing so she can shut the lid overnight and it keeps running.
powercfg /change standby-timeout-ac 0
powercfg /change monitor-timeout-ac 0
powercfg /change disk-timeout-ac 0
# SUB_BUTTONS / LIDACTION friendly aliases; GUIDs (4f971e89-... / 5ca83367-...) if aliases fail on some SKUs.
powercfg /SETACVALUEINDEX SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /SETACTIVE SCHEME_CURRENT

# 7. Desktop shortcut to the Status window
$desktop = [Environment]::GetFolderPath("Desktop")
$ws = New-Object -ComObject WScript.Shell
$sc = $ws.CreateShortcut("$desktop\Lead Submitter Status.lnk")
$sc.TargetPath = "$repo\installer\status.bat"; $sc.WorkingDirectory = $repo; $sc.Save()
Write-Host "Desktop shortcut 'Lead Submitter Status' created."

# 8. Start it now and wait for a FRESH heartbeat before showing status (cold Chrome launch +
#    page-token exchange can take a while on a fresh laptop - a fixed sleep can show a false STOPPED).
#    Poll the status command's own RUNNING/STOPPED verdict (single source of truth - same
#    collect_status logic the operator sees), so there is no second copy of the freshness rule.
Start-ScheduledTask -TaskName "LeadSubmitter"
Write-Host "Starting service and waiting for it to come alive (up to 90s)..."
$alive = $false
foreach ($i in 1..18) {
  Start-Sleep -Seconds 5
  $out = (python -m leadsubmitter status --once config.toml 2>&1 | Out-String)
  # case-SENSITIVE: the STOPPED line contains lowercase "running"; only the uppercase flag means alive
  if ($out -cmatch "RUNNING") { $alive = $true; break }
}
python -m leadsubmitter status --once config.toml
if (-not $alive) { Write-Warning "Service did not report a heartbeat yet - check data\run.log." }
Write-Host "`nInstall complete. It will now run at every logon and restart itself if it crashes."
