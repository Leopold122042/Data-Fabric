@echo off
setlocal
if not defined MEDFABRIC_OLLAMA_MODEL set "MEDFABRIC_OLLAMA_MODEL=gemma4:12b"
if not defined MEDFABRIC_DEMO_ALLOW_PRIVATE_NETWORK set "MEDFABRIC_DEMO_ALLOW_PRIVATE_NETWORK=1"
cd /d "%~dp0"
set "MEDFABRIC_PYTHON=python"
if exist ".venv\Scripts\python.exe" set "MEDFABRIC_PYTHON=.venv\Scripts\python.exe"
echo Using Python: %MEDFABRIC_PYTHON%
"%MEDFABRIC_PYTHON%" -c "import fastapi,uvicorn,duckdb,sqlglot,pyarrow,requests,openpyxl,xlrd; from zoneinfo import ZoneInfo; ZoneInfo('Asia/Shanghai')"
if errorlevel 1 (
    echo.
    echo Install dependencies using the selected Python:
    echo "%MEDFABRIC_PYTHON%" -m pip install -r requirements.txt
    goto :failed
)
"%MEDFABRIC_PYTHON%" initialize_data.py
if errorlevel 1 goto :failed
start "" http://127.0.0.1:8321/
"%MEDFABRIC_PYTHON%" -m uvicorn app:app --host 0.0.0.0 --port 8321 --reload --reload-dir api --reload-dir contracts --reload-dir execution --reload-dir management --reload-dir platform_core
if errorlevel 1 goto :failed
pause
exit /b 0

:failed
echo.
echo MedFabric did not start. Review the error above; existing data has been preserved.
pause
exit /b 1
