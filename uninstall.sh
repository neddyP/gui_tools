#!/bin/bash
exec /usr/bin/python3 -I "$(dirname "$(readlink -f "$0")")/installer.py" uninstall
