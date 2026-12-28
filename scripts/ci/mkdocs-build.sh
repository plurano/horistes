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
		# With a trailing slash, the symlink test would look at the target instead.
		if [[ "$path" == */ && "$path" != / ]]; then
			path=${path%/}
			continue
		fi
		[[ ! -L "$path" ]] || die "symlink path refused: $path"
		parent=$(dirname -- "$path")
		[[ "$parent" != "$path" ]] || return 0
		path=$parent
	done
	die "path exceeds 1024 components: $1"
}

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
site_dir=
venv=
arguments=("$@")
argument_count=${#arguments[@]}
((argument_count % 2 == 0)) || die 'expected --root DIR, --site-dir DIR and/or --venv DIR'
for ((index = 0; index < argument_count; index += 2)); do
	value=${arguments[index + 1]}
	[[ -n "$value" ]] || die "empty value for ${arguments[index]}"
	case "${arguments[index]}" in
		--root) root=$value ;;
		--site-dir) site_dir=$value ;;
		--venv) venv=$value ;;
		*) die "unknown argument: ${arguments[index]}" ;;
	esac
done

plain_path "$root"
root=$(cd -- "$root" && pwd -P)
for input in mkdocs.yml docs docs/index.md tools/docs_site.py tools/site_check.py; do
	plain_path "$root/$input"
	[[ -e "$root/$input" ]] || die "missing input: $root/$input"
done
[[ -d "$root/docs" ]] || die 'docs must be a directory'
symlink=$(find "$root/docs" -type l -print -quit)
[[ -z "$symlink" ]] || die "symlink input refused: $symlink"
doc_count=$(find "$root/docs" -type f -print | wc -l | tr -d ' ')
((doc_count >= 1 && doc_count <= 4096)) || die 'documentation count must be in 1..4096'
venv=${venv:-$root/.venv}
[[ "$venv" = /* ]] || venv="$PWD/$venv"
[[ -x "$venv/bin/mkdocs" ]] || die "missing $venv/bin/mkdocs; run make tools"

temporary_site=
cleanup() {
	if [[ -n "$temporary_site" ]]; then
		rm -rf -- "$temporary_site"
	fi
}
trap cleanup EXIT
if [[ -z "$site_dir" ]]; then
	temporary_site=$(mktemp -d)
	# TMPDIR may lead through a symlink; only a path the caller names is refused for that.
	site_dir=$(cd -- "$temporary_site" && pwd -P)
fi
[[ "$site_dir" = /* ]] || site_dir="$PWD/$site_dir"
plain_path "$site_dir"
if [[ -d "$site_dir" ]]; then
	symlink=$(find "$site_dir" -type l -print -quit)
	[[ -z "$symlink" ]] || die "symlink output refused: $symlink"
	# MkDocs empties the output folder before it builds, whatever the folder holds.
	entry=$(find "$site_dir" -mindepth 1 -print -quit)
	[[ -z "$entry" ]] || die "output folder is not empty: $site_dir"
elif [[ -e "$site_dir" ]]; then
	die "output is not a folder: $site_dir"
fi

"$venv/bin/mkdocs" build --strict --config-file "$root/mkdocs.yml" --site-dir "$site_dir"
[[ -f "$site_dir/index.html" && ! -L "$site_dir/index.html" ]] || die 'build produced no index.html'
"$venv/bin/python" "$root/tools/site_check.py" "$site_dir"
version=$("$venv/bin/python" -c 'from importlib.metadata import version; print(version("mkdocs-material"))')
printf 'PASS: mkdocs-material %s; %s documentation files built with --strict.\n' "$version" "$doc_count"
