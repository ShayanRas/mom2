# Running 24/7 via Windows Task Scheduler

> The `installer/install.ps1` script now automates everything below (task registration,
> power settings, status shortcut). This document remains as the manual reference.
>
> NOTE: install.ps1 registers the task with -RunLevel **Limited** (normal user), not Highest.
> Headful Chrome needs the interactive desktop session, NOT admin rights; "highest privileges"
> can launch a separately-rendered elevated session. If you register the task by hand, prefer
> Limited / leave "Run with highest privileges" UNchecked.

Goal: start `leadsubmitter` at logon, keep it running, restart on failure.

## Option A — Task Scheduler GUI
1. Open **Task Scheduler** → **Create Task** (not Basic).
2. **General:** name `leadsubmitter`; "Run only when user is logged on" (a real desktop
   session is required for headful Chrome); check "Run with highest privileges".
3. **Triggers:** New → "At log on" (your user).
4. **Actions:** New → Start a program:
   - Program/script: `C:\Users\<you>\Github_projects\mom2\.venv\Scripts\python.exe`
   - Arguments: `-m leadsubmitter config.toml`
   - Start in: `C:\Users\<you>\Github_projects\mom2`
5. **Settings:** check "If the task fails, restart every 1 minute" (up to 3 times);
   uncheck "Stop the task if it runs longer than".

## Option B — one-liner (PowerShell, run as your user)
```powershell
$repo = "C:\Users\<you>\Github_projects\mom2"
$action  = New-ScheduledTaskAction -Execute "$repo\.venv\Scripts\python.exe" `
           -Argument "-m leadsubmitter config.toml" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -RestartInterval (New-TimeSpan -Minutes 1) `
            -RestartCount 3 -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName "leadsubmitter" -Action $action -Trigger $trigger `
            -Settings $settings -RunLevel Highest
```

## Unattended-desktop prerequisites (REQUIRED — headful Chrome needs a live interactive session)
"Run at logon" only fires if someone logs on, and headful Chrome dies at a lock screen. So:
1. **Auto-logon on boot:** `netplwiz` → uncheck "Users must enter a user name and password" →
   enter the account password (or set `DefaultUserName`/`DefaultPassword`/`AutoAdminLogon` under
   `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon`). This makes the interactive
   session exist after an unattended reboot.
2. **Never lock / sleep / blank the display on AC:**
   - Settings → Accounts → Sign-in options → "If you've been away…": **Never**.
   - Settings → System → Power → Screen & sleep → on AC: Screen **Never**, Sleep **Never**.
   - Belt-and-suspenders: `powercfg /change monitor-timeout-ac 0` and
     `powercfg /change standby-timeout-ac 0`.
   - Disable the lock-screen screensaver, or set screensaver "On resume, display logon screen" OFF.
3. **Defer forced Windows Update reboots:** set **active hours** to span your day, and pause
   updates / set the metered-connection or group-policy deferral so the box doesn't reboot to a
   locked state unattended.
4. **Task runs in the interactive session:** keep "**Run only when user is logged on**" (NOT
   "whether logged on or not" — that runs in Session 0 with no desktop and breaks headful Chrome).

## Notes
- The **canary will detect** a stranded/locked session (probes stop landing → auto-pause + alert),
  but the steps above are the *prevention*; rely on detection only as the backstop.
- Logs print to stdout; to capture them, switch the action to
  `cmd /c "<repo>\.venv\Scripts\python.exe -m leadsubmitter config.toml > logs\out.txt 2>&1"`.
