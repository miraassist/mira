#!/usr/bin/env bash
# Prints the title and the notes of a release as they will be published: the
# title, an empty line, the notes. They come from docs/release-notes.md, whose
# first line is "# X.Y.Z: <what is new, in a few words>". The release workflow
# publishes exactly this; without a title for the version it ends here, before
# anything is published (docs/releasing.md).
#
#   scripts/release-notes.sh 0.59.0
set -euo pipefail

version="${1:-}"
version="${version#v}"
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
	echo "usage: scripts/release-notes.sh X.Y.Z (got \"${1:-}\")" >&2
	exit 2
fi

file="$(cd "$(dirname "$0")/.." && pwd)/docs/release-notes.md"
first="$(head -n 1 "$file")"
title="${first#\# }"
if [[ "$first" != "# $version: "* || ! "${title#"$version: "}" =~ [^[:space:]] ]]; then
	echo "docs/release-notes.md has no title for $version: its first line has to be \"# $version: <what is new>\", it is \"$first\"" >&2
	exit 1
fi
notes="$(tail -n +2 "$file" | sed '/[^[:space:]]/,$!d')"
if [[ -z "$notes" ]]; then
	echo "docs/release-notes.md has no notes under the title \"$title\"" >&2
	exit 1
fi
printf '%s\n\n%s\n' "$title" "$notes"
