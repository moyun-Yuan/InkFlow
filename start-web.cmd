@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
call "系统源码\启动\find-python.cmd"
if errorlevel 1 exit /b %errorlevel%
"%BOOK_PYTHON%" %BOOK_PY_FLAGS% -I -S -B -X utf8 "系统源码\启动\web_app.py" %*
exit /b %errorlevel%
