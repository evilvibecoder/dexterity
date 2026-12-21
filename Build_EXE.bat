@echo off
setlocal
cd /d "%~dp0"
title Build Fisch Macro EXE

call find_python.bat
if not defined PYCMD exit /b

echo Closing any running copy of FischMacro...
taskkill /im FischMacro.exe >nul 2>nul
timeout /t 2 /nobreak >nul
taskkill /f /im FischMacro.exe >nul 2>nul
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
del /f /q "%USERPROFILE%\Downloads\FischMacro.exe" >nul 2>nul

%PYCMD% -m pip install --upgrade pip
%PYCMD% -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo Install failed.
    pause
    exit /b
)

%PYCMD% -m PyInstaller --clean --onefile --noconsole --collect-all customtkinter --collect-submodules autofisch --add-data "LICENSE-autofisch.txt;." --add-data "LICENSE.txt;." --add-data "assets;assets" --name FischMacro fisch_macro.py
if errorlevel 1 (
    echo Build failed.
    pause
    exit /b
)

set DEST=%USERPROFILE%\Downloads
copy /y "dist\FischMacro.exe" "%DEST%\FischMacro.exe"
if errorlevel 1 (
    echo Could not copy to %DEST%. The exe is still in: %~dp0dist\FischMacro.exe
    pause
    exit /b
)

echo.
echo Done! Starting FischMacro...
start "" "%DEST%\FischMacro.exe"
exit /b 0
