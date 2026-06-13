@echo off
title Lead Submitter Status
cd /d "%~dp0.."
python -m leadsubmitter status config.toml
echo.
echo (status viewer exited)
pause
