# update.ps1 - pull the latest code and restart the service.
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $repo
git pull
python -m pip install -e .
if ($LASTEXITCODE -ne 0) { throw "pip install failed during update - NOT restarting (old version stays live)." }
Stop-ScheduledTask -TaskName "LeadSubmitter" -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName "LeadSubmitter"
Write-Host "Updated and restarted. Current status:"
Start-Sleep -Seconds 15
python -m leadsubmitter status --once config.toml
