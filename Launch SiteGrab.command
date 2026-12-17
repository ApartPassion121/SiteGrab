#!/bin/bash
# Older launcher: opens the SiteGrab page in your browser.
# Double-click SiteGrab.app for the Mac app window instead.
cd "$(dirname "$0")" || exit 1

if ! command -v python3 >/dev/null 2>&1; then
  echo "SiteGrab needs Python 3, and this Mac does not have it."
  echo
  echo "Install Apple's developer tools, then try again:"
  echo "  xcode-select --install"
  echo
  echo "Or install Python from https://www.python.org/downloads/"
  echo
  read -r -p "Press Return to close this window."
  exit 1
fi

exec ./bin/sitegrab --gui
