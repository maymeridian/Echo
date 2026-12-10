@echo off
rem packaging/windows/Update yt-dlp.bat
rem Author: maymeridian
rem Description: Updates yt-dlp, the video downloader in the Windows download, to its latest
rem              release. YouTube changes often, and an outdated yt-dlp stops working.

setlocal
title Update yt-dlp
cd /d "%~dp0"
if not exist "python\python.exe" goto not_extracted

rem Libraries installed for this user's own Python 3.12 are kept out, as in Start Echo.bat.
set "PYTHONUSERBASE=%~dp0python\user"
"python\python.exe" -m pip install --upgrade --disable-pip-version-check --no-warn-script-location "yt-dlp[default]"
echo.
echo Done. Restart Echo for the update to take effect.
pause
exit /b

:not_extracted
echo This folder is incomplete. Extract the whole zip file to a folder first.
pause
exit /b 1
