#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
# Build the docs with the hash-locked tools shared by the local gate and CI.
set -euo pipefail

die() {
	printf 'mkdocs-build: %s\n' "$*" >&2
	exit 1
}

plain_path() {
	local path=$1 parent depth
	for ((depth = 0; depth < 1024; depth++)); do
		[[ ! -L "$path" ]] || die "symlink path refused: $path"
		parent=$(dirname -- "$path")
		[[ "$parent" != "$path" ]] || return 0
		path=$parent
	done
	die "path exceeds 1024 components: $1"
}

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
site_dir=
arguments=("$@")
argument_count=${#arguments[@]}
((argument_count % 2 == 0)) || die 'expected --root DIR and/or --site-dir DIR'
for ((index = 0; index < argument_count; index += 2)); do
	value=${arguments[index + 1]}
	[[ -n "$value" ]] || die "empty value for ${arguments[index]}"
	case "${arguments[index]}" in
		--root) root=$value ;;
		--site-dir) site_dir=$value ;;
		*) die "unknown argument: ${arguments[index]}" ;;
	esac
done

plain_path "$root"
root=$(cd -- "$root" && pwd -P)
for input in mkdocs.yml docs docs/index.md tools/docs_site.py; do
	plain_path "$root/$input"
	[[ -e "$root/$input" ]] || die "missing input: $root/$input"
done
[[ -d "$root/docs" ]] || die 'docs must be a directory'
symlink=$(find "$root/docs" -type l -print -quit)
[[ -z "$symlink" ]] || die "symlink input refused: $symlink"
doc_count=$(find "$root/docs" -type f -print | wc -l | tr -d ' ')
((doc_count >= 1 && doc_count <= 8192)) || die 'documentation count must be in 1..8192'
[[ -x "$root/.venv/bin/mkdocs" ]] || die 'missing .venv/bin/mkdocs; run make tools'

temporary_site=
cleanup() {
	if [[ -n "$temporary_site" ]]; then
		rm -rf -- "$temporary_site"
	fi
}
trap cleanup EXIT
if [[ -z "$site_dir" ]]; then
	temporary_site=$(mktemp -d)
	site_dir=$temporary_site
fi
[[ "$site_dir" = /* ]] || site_dir="$PWD/$site_dir"
plain_path "$site_dir"
if [[ -d "$site_dir" ]]; then
	symlink=$(find "$site_dir" -type l -print -quit)
	[[ -z "$symlink" ]] || die "symlink output refused: $symlink"
fi

"$root/.venv/bin/mkdocs" build --strict --config-file "$root/mkdocs.yml" --site-dir "$site_dir"
[[ -f "$site_dir/index.html" && ! -L "$site_dir/index.html" ]] || die 'build produced no index.html'
version=$("$root/.venv/bin/python" -c 'from importlib.metadata import version; print(version("mkdocs-material"))')
printf 'PASS: mkdocs-material %s; %s documentation files built with --strict.\n' "$version" "$doc_count"
