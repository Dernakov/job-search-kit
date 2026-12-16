@echo off
rem Job Desk: the local web app over me\vacancies.xlsx. Close this window to stop it.
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" run.py app %*
) else (
  python run.py app %*
)
pause
