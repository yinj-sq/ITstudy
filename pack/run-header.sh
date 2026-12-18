#!/bin/sh
# ITstudy self-extracting installer header (Linux .run)
#
# This header is byte-concatenated in front of the payload tar.gz by
# pack/build-installer-ubuntu.ps1. Keep this file pure ASCII: the marker line
# below MUST be the last line of this file (ending with a newline), and the
# awk scan locates it by line number.
set -e

WORKDIR=$(mktemp -d "${TMPDIR:-/tmp}/itstudy-install.XXXXXX")
trap 'rm -rf "$WORKDIR"' EXIT

ARCHIVE_LINE=$(awk '/^__ITSTUDY_ARCHIVE_BELOW__$/ { print NR + 1; exit 0; }' "$0")
if [ -z "$ARCHIVE_LINE" ]; then
    echo "ERROR: installer is corrupted (archive marker not found)." >&2
    echo "Please re-download the .run package and verify its SHA256 checksum." >&2
    exit 1
fi

echo "[ITstudy] Extracting installer payload ..."
tail -n +"$ARCHIVE_LINE" "$0" | tar -xz -C "$WORKDIR"

cd "$WORKDIR"
/bin/bash ./installer.sh "$@"
# 传播安装器退出码；marker 行是归档边界，永远不会被执行
exit $?
__ITSTUDY_ARCHIVE_BELOW__
