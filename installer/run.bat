@echo off
REM Launched by Task Scheduler. Runs the service from the repo root, logging to data\run.log.
cd /d "%~dp0.."
if not exist data mkdir data
python -m leadsubmitter config.toml >> data\run.log 2>&1
