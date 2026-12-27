#!/bin/sh
# Opens OpenDive, or toggles it if it is already running.
cd "$(dirname "$(readlink -f "$0")")" && exec /usr/bin/python3 -m opendive "$@"
