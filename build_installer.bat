@echo off
setlocal
cd /d "%~dp0"

echo [1/2] Building macro_app.exe...
py -m PyInstaller --noconfirm --clean macro_app.spec
if errorlevel 1 goto :error

set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
    echo.
    echo Inno Setup 6 not found:
    echo   %ISCC%
    echo Install it from https://jrsoftware.org/isinfo.php
    goto :error
)

echo.
echo [2/2] Building SlowlyMacroV1-Setup.exe...
"%ISCC%" installer.iss
if errorlevel 1 goto :error

echo.
echo Done:
echo   dist\macro_app.exe
echo   dist\SlowlyMacroV1-Setup.exe
exit /b 0

:error
echo.
echo Build failed.
exit /b 1
