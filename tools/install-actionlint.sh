#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
# Install only after comparing every linked module with the reviewed lock.
set -euo pipefail

# Visible URL arguments let the same host audit cover every invocation.
if [[ $# != 3 || -z $1 || $2 != https://proxy.golang.org || $3 != https://sum.golang.org ]]; then
  echo 'usage: bash tools/install-actionlint.sh OUTPUT_DIRECTORY|--refresh https://proxy.golang.org https://sum.golang.org' >&2
  exit 2
fi
lock="$(dirname "$0")/actionlint.sum"
version=$(awk '$1 == "github.com/astral-sh/actionlint" { print $2 }' "$lock")
[[ "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]] || {
  echo "Missing, duplicate or invalid actionlint version in $lock" >&2
  exit 1
}
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
export GOTOOLCHAIN=local GOPROXY="$2" GOSUMDB="${3#https://}"
export GONOPROXY=none GONOSUMDB=none
export GOWORK=off GOBIN="$scratch"
go -C "$scratch" install -p 2 -trimpath "github.com/astral-sh/actionlint/cmd/actionlint@$version"
go version -m "$scratch/actionlint" |
  awk '$1 == "mod" || $1 == "dep" { print $2, $3, $4 }' |
  LC_ALL=C sort >"$scratch/modules"
grep -Fq "github.com/astral-sh/actionlint $version h1:" "$scratch/modules"
if [[ $1 == --refresh ]]; then
  # Stage next to the lock so replacement stays on the same filesystem.
  staging=$(mktemp -d "${lock}.tmp.XXXXXX")
  trap 'rm -rf -- "$scratch" "$staging"' EXIT
  cp "$scratch/modules" "$staging/actionlint.sum"
  mv -f -- "$staging/actionlint.sum" "$lock"
else
  diff -u "$lock" "$scratch/modules"
  mkdir -p -- "$1"
  install -m 755 "$scratch/actionlint" "$1/actionlint"
fi
