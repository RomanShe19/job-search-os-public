#!/bin/sh
set -eu
exec python3 "$(dirname "$0")/check_sheets_oauth_token.py" "$@"
