#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
# Run the pinned binary so a lock refresh cannot silently lose queue support.
set -euo pipefail

linter=${1:?expected a path to the verified actionlint executable}
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
for keys in 'queue: single' 'queue: max' 'queue: wrong' \
  'queue: max, cancel-in-progress: true' 'queue: max, queue: single' 'queue: max, unexpected: true'; do
  cat >"$scratch/test.yml" <<YAML
on: push
jobs:
  lint:
    runs-on: ubuntu-latest
    concurrency: {group: test, $keys}
    steps:
      - run: echo ok
YAML
  case "$keys" in
    'queue: single'|'queue: max') expected=0 ;;
    *) expected=1 ;;
  esac
  status=0
  "$linter" "$scratch/test.yml" >"$scratch/report" 2>&1 || status=$?
  if [[ $status != "$expected" ]] || { [[ $status == 1 ]] && ! grep -Fq '[syntax-check]' "$scratch/report"; }; then
    cat "$scratch/report" >&2
    echo "$keys: expected status $expected, got $status" >&2
    exit 1
  fi
  echo "Verified $keys (status $status)"
done
