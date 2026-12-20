{{#if (eq dotter.os "windows")}}
@echo off
python scripts\installer\clash_verge.py
if errorlevel 1 exit /b 1
python scripts\installer\rustdesk.py
{{else}}
#!/bin/sh
python3 scripts/installer/clash_verge.py || exit 1
exec python3 scripts/installer/rustdesk.py
{{/if}}
