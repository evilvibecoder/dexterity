@echo off
setlocal
cd /d "%~dp0"
title Build Dexterity

rem Builds a folder (Dexterity.exe + _internal) instead of one self-unpacking exe:
rem one-file PyInstaller builds often get flagged by antivirus as a false positive.
rem Before a new release, update the version numbers in version_info.txt.

call "%~dp0find_python.bat"
if not defined PYCMD exit /b

set DEST=%USERPROFILE%\Downloads\Dexterity

echo Closing any running copy of Dexterity...
taskkill /im Dexterity.exe >nul 2>nul
timeout /t 2 /nobreak >nul
taskkill /f /im Dexterity.exe >nul 2>nul
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

%PYCMD% -m pip install --upgrade pip
%PYCMD% -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo Install failed.
    pause
    exit /b
)

%PYCMD% -m PyInstaller --noconfirm --clean --onedir --noconsole --noupx --version-file version_info.txt --collect-all customtkinter --collect-submodules autofisch --add-data "LICENSE-autofisch.txt;." --add-data "LICENSE.txt;." --add-data "assets;assets" --name Dexterity fisch_macro.py
if errorlevel 1 (
    echo Build failed.
    pause
    exit /b
)

copy /y README.txt "dist\Dexterity\" >nul
copy /y LICENSE.txt "dist\Dexterity\" >nul
copy /y LICENSE-autofisch.txt "dist\Dexterity\" >nul

rem Copy to Downloads\Dexterity. Your settings files there are kept; only the old
rem _internal folder is replaced so no stale files are left behind.
if exist "%DEST%\_internal" rmdir /s /q "%DEST%\_internal"
robocopy "dist\Dexterity" "%DEST%" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (
    echo Could not copy to %DEST%. The build is still in: %~dp0dist\Dexterity
    pause
    exit /b
)

echo.
echo Done! The program is in %DEST%
echo To share it, zip that whole folder (Dexterity.exe needs the _internal folder next to it),
echo but leave out fischmacro_ui.json, fischmacro_settings.json, fisch_debug and theme_images.
echo Starting Dexterity...
start "" "%DEST%\Dexterity.exe"
exit /b 0
