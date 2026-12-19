@echo off
rem Called inside the launcher's setlocal with the project root as the working directory.
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "BOOK_PYTHON="
set "BOOK_PY_FLAGS="
if exist ".build\venv\Scripts\python.exe" call :probe ".build\venv\Scripts\python.exe"
if not defined BOOK_PYTHON if exist ".venv\Scripts\python.exe" call :probe ".venv\Scripts\python.exe"
if not defined BOOK_PYTHON (
    where py.exe >nul 2>nul && call :probe "py.exe" -3
)
if not defined BOOK_PYTHON (
    for /f "delims=" %%P in ('where python.exe 2^>nul') do (
        if not defined BOOK_PYTHON if %%~zP GTR 0 call :probe "%%P"
    )
)
if defined BOOK_PYTHON exit /b 0
echo 未找到可用的 Python 3.10 或以上版本，请先安装后重试。 1>&2
exit /b 1

:probe
"%~1" %~2 -I -S -B -c "import sys, sqlite3; sys.exit(sys.version_info < (3,10))" <nul >nul 2>nul
if errorlevel 1 exit /b 0
set "BOOK_PYTHON=%~1"
set "BOOK_PY_FLAGS=%~2"
exit /b 0
