@echo off
setlocal
cd /d "%~dp0"
title Fisch Macro Launcher

call find_python.bat
if not defined PYCMD exit /b

if not exist ".deps_v5" (
    echo Installing dependencies, one time only...
    %PYCMD% -m pip install --upgrade pip
    %PYCMD% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Dependency install failed.
        pause
        exit /b
    )
    echo done > .deps_v5
)

%PYCMD% fisch_macro.py
if errorlevel 1 pause
