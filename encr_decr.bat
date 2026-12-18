@echo off
setlocal

if /i "%~1"=="enc" goto encrypt
if /i "%~1"=="decr" goto decrypt

echo Usage: %~nx0 enc^|decr
echo   enc  Rename every .exe under this folder to a unique .zip filename.
echo   decr Restore the original filenames and relative paths.
exit /b 2

:encrypt
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0encr_decr.ps1" -Mode enc
exit /b %ERRORLEVEL%

:decrypt
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0encr_decr.ps1" -Mode decr
exit /b %ERRORLEVEL%
