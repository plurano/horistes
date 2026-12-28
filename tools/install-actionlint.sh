#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
# Install only after comparing every linked module with the reviewed lock.
set -euo pipefail

if [[ $# != 1 || -z $1 ]]; then
  echo 'usage: bash tools/install-actionlint.sh OUTPUT_DIRECTORY|--refresh' >&2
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
export GOTOOLCHAIN=local GOPROXY=https://proxy.golang.org GOSUMDB=sum.golang.org
export GOWORK=off GOBIN="$scratch"
go -C "$scratch" install -p 2 -trimpath "github.com/astral-sh/actionlint/cmd/actionlint@$version"
go version -m "$scratch/actionlint" |
  awk '$1 == "mod" || $1 == "dep" { print $2, $3, $4 }' |
  LC_ALL=C sort >"$scratch/modules"
grep -Fq "github.com/astral-sh/actionlint $version h1:" "$scratch/modules"
if [[ $1 == --refresh ]]; then
  cp "$scratch/modules" "$lock"
else
  diff -u "$lock" "$scratch/modules"
  mkdir -p -- "$1"
  install -m 755 "$scratch/actionlint" "$1/actionlint"
fi
