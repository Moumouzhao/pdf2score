@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [pdf2score] .venv\Scripts\python.exe not found.
  echo [pdf2score] Create the virtual environment first.
  pause
  exit /b 1
)
echo [pdf2score] Starting local UI at http://127.0.0.1:8765/
".venv\Scripts\python.exe" -m pdf2score.web --port 8765
if errorlevel 1 pause
endlocal
