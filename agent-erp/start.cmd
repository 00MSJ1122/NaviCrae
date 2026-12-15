@echo off
setlocal
cd /d "%~dp0"
set "AGENT_ERP_PYTHON=%~dp0..\commerce-ai-hub\.venv\Scripts\python.exe"
if not exist "%AGENT_ERP_PYTHON%" (
  echo Agent Python environment was not found.
  pause
  exit /b 1
)
docker start agent-erp-mysql commerce-agents-mysql
if errorlevel 1 (
  echo Start Docker Desktop and check the two local database containers.
  pause
  exit /b 1
)
"%AGENT_ERP_PYTHON%" scripts\run_local.py
if errorlevel 1 pause
