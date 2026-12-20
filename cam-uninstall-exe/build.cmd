@echo off
rem Rebuild uninstall.exe. Requires Go and rsrc (github.com/akavel/rsrc) on PATH.
cd /d "%~dp0"
if exist "..\uninstall.ps1" copy /Y "..\uninstall.ps1" "uninstall.ps1" >nul
rsrc -manifest app.manifest -arch amd64 -o rsrc_windows_amd64.syso || exit /b 1
go build -trimpath -ldflags "-H=windowsgui -s -w" -o uninstall.exe . || exit /b 1
