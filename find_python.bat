@echo off
rem Sets PYCMD to a working Python, installing it if needed.
set PYCMD=
py -3 --version >nul 2>nul && set "PYCMD=py -3"
if defined PYCMD goto :eof
python --version >nul 2>nul && set "PYCMD=python"
if defined PYCMD goto :eof
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
    set "PYCMD="%LocalAppData%\Programs\Python\Python312\python.exe""
    goto :eof
)

echo Real Python not found ^(the Microsoft Store shortcut does not count^).
echo Installing Python 3.12, please wait...
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
    set "PYCMD="%LocalAppData%\Programs\Python\Python312\python.exe""
    goto :eof
)
echo.
echo Could not finish the Python install automatically.
echo Please install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^),
echo then run this again.
pause
exit /b 1
