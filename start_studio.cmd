@echo off
cd /d "%~dp0"
if exist "D:\miniconda3\python.exe" (
  "D:\miniconda3\python.exe" -X utf8 -m scholar.studio --open
) else (
  python -X utf8 -m scholar.studio --open
)
if errorlevel 1 pause
