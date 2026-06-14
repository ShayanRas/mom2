' run_hidden.vbs - launch the daemon (run.bat) with NO visible window.
'
' Why this exists: Task Scheduler running run.bat directly opens a blank console window that
' HOLDS the python process. A non-technical operator can close that window and silently kill
' the daemon. wscript.exe + window-style 0 hides it completely - no window, no taskbar button,
' nothing to close.
'
' Why it WAITS (WaitOnReturn = True): this process must stay alive for the daemon's whole
' lifetime and return run.bat's exit code, so Task Scheduler still sees a crash (non-zero) and
' restarts it per -RestartCount. A fire-and-forget launch would hide the window but make Task
' Scheduler think the task finished instantly, breaking restart-on-crash.
'
' Runs in the logged-in interactive desktop session (headful Chrome requires it - it cannot
' render in a non-interactive service session).
Option Explicit
Dim sh, here, code
Set sh = CreateObject("WScript.Shell")
here = Left(WScript.ScriptFullName, InStrRev(WScript.ScriptFullName, "\"))
code = sh.Run("cmd /c """ & here & "run.bat""", 0, True)
WScript.Quit code
