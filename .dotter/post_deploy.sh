#!/bin/sh
python3 scripts/installer/clash_verge.py || exit 1
exec python3 scripts/installer/rustdesk.py
