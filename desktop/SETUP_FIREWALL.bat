@echo off
set "GB_FIREWALL_SCRIPT=%~dp0SETUP_FIREWALL.ps1"
powershell -NoProfile -Command "$q=[char]34; Start-Process powershell -Verb RunAs -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -NoExit -File '+$q+$env:GB_FIREWALL_SCRIPT+$q)"
