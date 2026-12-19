@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
set "CONFIG_DIR=%LOCALAPPDATA%\FluxerPatchBridge"
set "CONFIG_FILE=%CONFIG_DIR%\config.txt"
set "MANIFEST=%~dp0patches\manifest.json"
if not exist "!MANIFEST!" (
    echo Internal error: manifest not found at !MANIFEST!
    pause
    exit /b 1
)
set "PYTHON="
set "PY_ARGS="

where py >nul 2>&1
if not errorlevel 1 (
    set "PYTHON=py"
    set "PY_ARGS=-3"
)
if not defined PYTHON (
    where python >nul 2>&1
    if not errorlevel 1 set "PYTHON=python"
)
if not defined PYTHON goto :install_python

REM Developer flags for GPU selection and encoding/decoding support
REM These flags must work well for igpu/hardware gpu selection and work with encoding/decoding
if /i "%~1"=="--igpu" set "PY_ARGS=--igpu %PY_ARGS%" && shift
if /i "%~1"=="--hardware-gpu" set "PY_ARGS=--hardware-gpu %PY_ARGS%" && shift
if /i "%~1"=="--encode" set "PY_ARGS=--encode %PY_ARGS%" && shift
if /i "%~1"=="--decode" set "PY_ARGS=--decode %PY_ARGS%" && shift
%PYTHON% %PY_ARGS% --version >nul 2>&1
if errorlevel 1 goto :install_python

if /i "%~1"=="check" goto :check_arg
if /i "%~1"=="dry-run" goto :dry_run_arg
if /i "%~1"=="apply" goto :apply_arg
if /i "%~1"=="rollback" goto :rollback_arg
goto :menu

:menu
echo.
echo ========================================
echo       Fluxer Patch Bridge
echo ========================================
echo.
echo This tool checks reviewed Fluxer patches before applying them.
echo It does not blindly install Discord-only Vencord/OpenAsar patches.
echo.
set "FLUXER_ROOT="
if exist "%CONFIG_FILE%" for /f "usebackq delims=" %%I in ("%CONFIG_FILE%") do if not defined FLUXER_ROOT set "FLUXER_ROOT=%%I"
if defined FLUXER_ROOT if exist "%FLUXER_ROOT%" (
    echo Saved Fluxer location found: %FLUXER_ROOT%
    choice /c YN /n /m "Use this location? [Y/N]: "
    if errorlevel 2 set "FLUXER_ROOT="
)
if not defined FLUXER_ROOT set /p "FLUXER_ROOT=Paste the full path to your Fluxer folder: "
if not defined FLUXER_ROOT goto :cancelled
set "FLUXER_ROOT=%FLUXER_ROOT:"=%"
rem Normalize the path so a trailing backslash cannot escape the command quote.
for %%I in ("%FLUXER_ROOT%") do set "FLUXER_ROOT=%%~fI"
if "%FLUXER_ROOT:~-1%"=="\" if not "%FLUXER_ROOT:~3%"=="" set "FLUXER_ROOT=%FLUXER_ROOT:~0,-1%"
if not exist "%FLUXER_ROOT%" (
    echo Folder not found: %FLUXER_ROOT%
    pause
    exit /b 1
)
rem Accept either the Fluxer folder or Fluxer.exe pasted by the user.
set "ROOT_EXTENSION="
for %%I in ("%FLUXER_ROOT%") do set "ROOT_EXTENSION=%%~xI"
if /i "!ROOT_EXTENSION!"==".exe" (
    echo Fluxer.exe detected. Using its installation folder instead.
    for %%I in ("%FLUXER_ROOT%") do set "FLUXER_ROOT=%%~dpI"
    for %%I in ("%FLUXER_ROOT%") do set "FLUXER_ROOT=%%~fI"
)
if not exist "%FLUXER_ROOT%\resources" if exist "%FLUXER_ROOT%\current\resources" (
    echo Fluxer current installation detected. Using its current folder instead.
    set "FLUXER_ROOT=%FLUXER_ROOT%\current"
)
if not exist "%CONFIG_DIR%" md "%CONFIG_DIR%" >nul 2>&1
>"%CONFIG_FILE%" echo %FLUXER_ROOT%
echo.
echo [1] Check only - recommended first
echo [2] Dry run - show what would change
echo [3] Apply patches
echo [4] Roll back the last apply
echo [5] Slim build (OpenAsar-style): preview only
echo [6] Slim build: install slim app.asar - close Fluxer first
echo [7] Slim build: restore original app.asar
echo [8] Run garbage collection
choice /c 12345678Q /n /m "Choose an action: "
if errorlevel 9 goto :finished
if errorlevel 8 goto :gc_collect
if errorlevel 7 goto :slim_restore
if errorlevel 6 goto :slim_install
if errorlevel 5 goto :slim_dry
if errorlevel 4 goto :rollback
if errorlevel 3 goto :apply_gpu
if errorlevel 2 goto :dry_run
if errorlevel 1 goto :check

:check_arg
set "FLUXER_ROOT=%~2"
goto :check

:dry_run_arg
set "FLUXER_ROOT=%~2"
goto :dry_run

:apply_arg
set "FLUXER_ROOT=%~2"
goto :apply

:rollback_arg
set "FLUXER_ROOT=%~2"
goto :rollback

:check
echo Checking compatibility. No files will be changed.
%PYTHON% %PY_ARGS% -m fluxer_patch_bridge.cli check --root "%FLUXER_ROOT%" --manifest "patches\manifest.json"
set "RESULT=%errorlevel%"
goto :finished

:dry_run
echo Dry run. No files will be changed.
%PYTHON% %PY_ARGS% -m fluxer_patch_bridge.cli apply --root "%FLUXER_ROOT%" --manifest "patches\manifest.json" --dry-run
set "RESULT=%errorlevel%"
goto :finished

:apply
echo Applying reviewed patches and creating a backup...
%PYTHON% %PY_ARGS% -m fluxer_patch_bridge.cli apply --root "%FLUXER_ROOT%" --manifest "patches\manifest.json"
set "RESULT=%errorlevel%"
goto :finished

:rollback
echo Restoring the last backup...
%PYTHON% %PY_ARGS% -m fluxer_patch_bridge.cli rollback --root "%FLUXER_ROOT%"
set "RESULT=%errorlevel%"
goto :finished

:slim_dry
echo Slim build preview. No files will be changed.
%PYTHON% %PY_ARGS% -m fluxer_patch_bridge.cli openasar --root "%FLUXER_ROOT%" --dry-run
set "RESULT=%errorlevel%"
goto :finished

:slim_install
echo Installing slim app.asar (a backup of the original is kept)...
%PYTHON% %PY_ARGS% -m fluxer_patch_bridge.cli openasar --root "%FLUXER_ROOT%"
set "RESULT=%errorlevel%"
goto :finished

:gc_collect
echo Running garbage collection...
set "GC_ROOT="
if exist "%CONFIG_FILE%" for /f "usebackq delims=" %%I in ("%CONFIG_FILE%") do set "GC_ROOT=%%I"
if defined GC_ROOT if exist "%GC_ROOT%\.fluxer-patch-bridge\backups" (
    forfiles /p "%GC_ROOT%\.fluxer-patch-bridge\backups" /s /d -30 /c "cmd /c rd /q /s @path" 2>nul
)
echo GC complete - old backups older than 30 days pruned
set "RESULT=0"
goto :finished

:slim_restore
echo Restoring the original app.asar...
%PYTHON% %PY_ARGS% -m fluxer_patch_bridge.cli openasar --root "%FLUXER_ROOT%" --restore
set "RESULT=%errorlevel%"
goto :finished

:finished
echo.
if errorlevel 1 (echo The operation failed. Read the message above.) else (echo Done.)
pause
exit /b %RESULT%

:install_python
echo Python 3 was not found. The script can install it automatically using winget.
where winget >nul 2>&1
if errorlevel 1 goto :missing_python
choice /c YN /n /m "Install Python 3.13 and add it to PATH now? [Y/N]: "
if errorlevel 2 goto :cancelled
echo Installing Python. This may take a minute...
winget install --id Python.Python.3.13 -e --scope user --accept-source-agreements --accept-package-agreements --override "/quiet InstallAllUsers=0 PrependPath=1 Include_test=0"
if errorlevel 1 (
    echo Python installation failed. Try installing it manually.
    pause
    exit /b 1
)
echo Python installed. Refreshing the launcher...
set "PATH=%LOCALAPPDATA%\Programs\Python\Python313;%LOCALAPPDATA%\Programs\Python\Python313\Scripts;%PATH%"
where py >nul 2>&1
if not errorlevel 1 (
    set "PYTHON=py"
    set "PY_ARGS=-3"
)
if not defined PYTHON (
    where python >nul 2>&1
    if not errorlevel 1 set "PYTHON=python"
)
if not defined PYTHON goto :missing_python
%PYTHON% %PY_ARGS% --version >nul 2>&1
if errorlevel 1 goto :missing_python
goto :after_python

:after_python
if /i "%~1"=="check" goto :check_arg
if /i "%~1"=="dry-run" goto :dry_run_arg
if /i "%~1"=="apply" goto :apply_arg
if /i "%~1"=="rollback" goto :rollback_arg
goto :menu

:missing_python
echo Python could not be installed automatically.
echo Install Python 3 from https://www.python.org/downloads/ and enable Add Python to PATH.
pause
exit /b 1

:cancelled
echo No changes were made.
exit /b 0
