@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [pdf2score] .venv\Scripts\python.exe not found.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean pdf2score.spec
if errorlevel 1 (
  echo [pdf2score] build failed.
  pause
  exit /b 1
)
echo [pdf2score] built dist\pdf2score\pdf2score.exe
endlocal
