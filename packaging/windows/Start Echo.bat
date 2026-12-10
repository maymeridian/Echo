@echo off
rem packaging/windows/Start Echo.bat
rem Author: maymeridian
rem Description: Starts Echo from the Windows download and opens it in the browser.
rem              - Runs the Python and Deno in this folder, so nothing has to be installed.
rem              - Keeps voices and takes in LOCALAPPDATA\Echo\data, where a newer
rem                download finds them.
rem              - If Echo is already running, only opens the browser.

setlocal
title Echo
cd /d "%~dp0"

rem 1. Settings: the data folder and the port can be set before starting.
if not defined ECHO_DATA set "ECHO_DATA=%LOCALAPPDATA%\Echo\data"
if not defined ECHO_PORT set "ECHO_PORT=8000"
set "ECHO_URL=http://127.0.0.1:%ECHO_PORT%"

rem 2. Check that the folder is complete: Windows can open this file from inside the zip.
if not exist "python\python.exe" goto not_extracted

rem 3. Deno goes first on the PATH: yt-dlp needs a JavaScript runtime for YouTube links.
rem    Libraries installed for this user's own Python 3.12 are kept out of Echo by
rem    pointing Python's user folder at one that does not exist.
set "PATH=%~dp0deno;%PATH%"
set "PYTHONUSERBASE=%~dp0python\user"

rem 4. If Echo already answers on the port, only open the browser.
powershell -NoProfile -Command "try { $c = Invoke-RestMethod -TimeoutSec 2 '%ECHO_URL%/api/config'; if ($c.version) { exit 0 } } catch {}; exit 1" >nul 2>&1
if not errorlevel 1 goto open_only

rem 5. Open the browser as soon as Echo answers, waiting up to about five minutes.
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "for ($i = 0; $i -lt 300; $i++) { try { Invoke-RestMethod -TimeoutSec 1 '%ECHO_URL%/api/config' | Out-Null; Start-Process '%ECHO_URL%'; break } catch { Start-Sleep -Seconds 1 } }"

rem 6. Run Echo in this window until the window is closed.
echo Echo is starting. The browser opens at %ECHO_URL% when it is ready.
echo Echo downloads its models (about 230 MB) the first time it needs each of them,
echo so the first recording and the first take take longer.
echo Keep this window open while you practise; closing it stops Echo.
echo Voices and takes are kept in "%ECHO_DATA%".
echo.
"python\python.exe" -m echo_voice.cli serve --port %ECHO_PORT%
echo.
echo Echo has stopped. If the message above says that the address is already in
echo use, another program is using port %ECHO_PORT%.
pause
exit /b

:open_only
start "" "%ECHO_URL%"
exit /b

:not_extracted
echo This folder is incomplete. Extract the whole zip file to a folder first,
echo then open "Start Echo.bat" in that folder.
pause
exit /b 1
