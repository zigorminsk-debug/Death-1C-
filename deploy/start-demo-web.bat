@echo off
cd /d "%~dp0"
echo Запуск Death-1C в демо-режиме с веб-интерфейсом http://127.0.0.1:8080 ...
start "" http://127.0.0.1:8080
death-1c.exe --demo --web --web-port 8080
pause
