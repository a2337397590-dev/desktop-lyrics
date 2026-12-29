@echo off
setlocal
taskkill /F /IM SeaWaveLyrics.exe >nul 2>&1
powershell -NoProfile -Command "$ErrorActionPreference='SilentlyContinue'; $d=[Environment]::GetFolderPath('Desktop'); $s=[Environment]::GetFolderPath('Startup'); Remove-Item -LiteralPath (Join-Path $d '海浪歌词.lnk') -Force; Remove-Item -LiteralPath (Join-Path $s '海浪歌词.lnk') -Force"
cd /d "%TEMP%"
timeout /t 2 >nul
rmdir /s /q "%~dp0."
endlocal
