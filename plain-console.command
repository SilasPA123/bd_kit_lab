#!/usr/bin/env bash
# macOS double-click wrapper. The real script is plain-console.sh, next to this file.
#
# `bash <script>` and not `exec <script>`: an executable bit is a property of the file system, and
# it does not always survive the trip. A zip can carry it (GitHub's does, mode 100755, checked), but
# a copy onto a USB stick, an extraction by some other unarchiver, or a sync through a share can all
# drop it, and then exec'ing the file is "Permission denied" while `bash` runs it perfectly. This
# file still needs its own bit, because Finder is what launches it.
#
# If macOS refuses to open THIS file ("cannot be opened because it is from an unidentified
# developer", or "Apple could not verify..."), that is Gatekeeper and not a fault in the kit:
# anything downloaded carries a quarantine flag. Right-click the file, choose Open, and confirm
# once. Or open Terminal, cd to this folder, and run:  bash plain-console.sh
cd "$(dirname "$0")" || exit 1
exec bash ./plain-console.sh "$@"
