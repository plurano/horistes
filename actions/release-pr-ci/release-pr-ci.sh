#!/usr/bin/env bash

# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2

# Ported from plurano/golusoris scripts/ci/release-pr-ci.sh (commit 604bda3),
# originally plurano/goenvoy tools/release-pr-ci.sh (commit 7b77e31).
# Caller permissions: actions: write, pull-requests: read.
# Approve waiting CI runs on listed release pull request heads and report late runs.
# The runs of a pull request opened with the repository token wait for an
# approval and report no check until then, and main requires the CI success
# check.
#   usage: actions/release-pr-ci/release-pr-ci.sh OWNER/REPO
#   needs: gh with a token that may read pull requests and write actions
#   env:   RELEASE_PR_CI_TRIES (default 18), RELEASE_PR_CI_WAIT seconds (default 10),
#          RELEASE_PR_CI_LIST_BACKOFF seconds (default 2),
#          RELEASE_PR_EXPECTED=true when release-please reported a pull request,
#          RELEASE_PR_EXPECTED_BRANCHES (optional whitespace-separated release branches)
set -euo pipefail

if [ $# -ne 1 ]; then
	echo "usage: ${0##*/} OWNER/REPO" >&2
	exit 2
fi
REPO="$1"
GH="${GH_BIN:-gh}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=actions/verified-download/verified-download.sh
. "$script_dir/../verified-download/verified-download.sh"

# Bound each forge request, including the approval POST.
forge() {
	run_with_deadline 60 "$GH" "$@"
}

TRIES="${RELEASE_PR_CI_TRIES:-18}"
WAIT="${RELEASE_PR_CI_WAIT:-10}"
BASE="${RELEASE_PR_CI_LIST_BACKOFF:-2}"
if [[ ! "$TRIES" =~ ^[1-9][0-9]?$ ]] || [[ ! "$WAIT" =~ ^[0-9]{1,3}$ ]] || [[ ! "$BASE" =~ ^[0-9]{1,2}$ ]]; then
	echo "error: unexpected RELEASE_PR_CI_TRIES, RELEASE_PR_CI_WAIT or RELEASE_PR_CI_LIST_BACKOFF" >&2
	exit 2
fi
# Leading zeros would otherwise read as octal, and 08 or 09 abort the arithmetic.
WAIT=$((10#$WAIT))
BASE=$((10#$BASE))

EXPECTED="${RELEASE_PR_EXPECTED:-false}"
if [ "$EXPECTED" != true ] && [ "$EXPECTED" != false ]; then
	echo "error: unexpected RELEASE_PR_EXPECTED" >&2
	exit 2
fi

readonly LIST_ATTEMPTS=3 PR_LIMIT=30 RUN_LIMIT=100
readonly RELEASE_BRANCH='^release-please--[A-Za-z0-9._/-]+$'
names="${RELEASE_PR_EXPECTED_BRANCHES:-}"
read -r -a wanted <<< "${names//[[:space:]]/ }"
if ((${#wanted[@]} > PR_LIMIT)); then
	echo "error: RELEASE_PR_EXPECTED_BRANCHES accepts at most $PR_LIMIT names" >&2
	exit 2
fi
for ((index = 0; index < ${#wanted[@]}; index++)); do
	if [[ ! "${wanted[index]}" =~ $RELEASE_BRANCH ]]; then
		echo "error: invalid branch in RELEASE_PR_EXPECTED_BRANCHES: ${wanted[index]}" >&2
		exit 2
	fi
done

# Keep partial output from failed requests out of the list.
list_prs() {
	local -r transient_regex='HTTP 50[0-9]|HTTP 429|[Rr]ate limit|502 Bad Gateway|503 Service Unavailable|504 Gateway Time-?out|connection reset|connection refused|[Tt]imeout|deadline exceeded|no such host|[Tt]emporary failure in name resolution|EOF|TLS handshake'
	local listed="" attempt err err_file
	err_file="$(mktemp "${TMPDIR:-/tmp}/release-pr-ci.XXXXXX")" || return 1

	for ((attempt = 1; attempt <= LIST_ATTEMPTS; attempt++)); do
		if listed="$(forge pr list --repo "$REPO" --state open --label 'autorelease: pending' \
			--limit "$PR_LIMIT" --json headRefName,headRefOid,isCrossRepository \
			--jq '.[] | "\(.headRefName) \(.headRefOid) \(.isCrossRepository)"' 2>"$err_file")"; then
			break
		fi
		err="$(cat "$err_file")"
		# Retry only transient forge or network errors, at most LIST_ATTEMPTS times.
		if [[ ! "$err" =~ $transient_regex ]] || [ "$attempt" -eq "$LIST_ATTEMPTS" ]; then
			echo "error: could not list open release pull requests" >&2
			[ -n "$err" ] && printf '%s\n' "$err" >&2
			rm -f "$err_file"
			return 1
		fi
		if [ "$BASE" -gt 0 ]; then
			sleep $((attempt * BASE + RANDOM % BASE))
		fi
	done
	rm -f "$err_file"
	printf '%s\n' "$listed"
}

# The author depends on the release token. Select same-repository release branches.
release_heads() {
	local listed row branch sha cross
	listed="$(list_prs)" || return 1
	HEADS=""
	for ((row = 0; row < PR_LIMIT; row++)); do
		read -r branch sha cross || break
		if [[ "$branch" =~ $RELEASE_BRANCH ]] && [ "$cross" = false ]; then
			HEADS+="${HEADS:+$'\n'}$branch $sha"
		fi
	done <<< "$listed"
	if ((row == PR_LIMIT && !pr_warned)); then
		echo "::warning title=release-pr-ci limit::Only the first $PR_LIMIT pull requests were checked. More may be pending." >&2
		pr_warned=1
	fi
}

# Match a whole branch field in the current page, including its first row.
missing_branches() {
	local index name
	for ((index = 0; index < ${#wanted[@]}; index++)); do
		name="${wanted[index]}"
		if [[ $'\n'$HEADS != *$'\n'"$name "* ]]; then
			printf '%s\n' "$name"
		fi
	done
}

# A pull request release-please has just opened can be missing from the list for a moment.
pr_warned=0
failed=0
for ((try = 1; try <= TRIES; try++)); do
	if ! release_heads; then
		if ((try == 1)); then
			exit 1
		fi
		# HEADS and missing still describe the last successful listing.
		echo "::error title=release-pr-ci::Could not list open release pull requests on try $try. Processing the last successful list." >&2
		failed=1
		break
	fi
	missing="$(missing_branches)"
	if ((try == TRIES)) || [[ -z "$missing" && ( -n "$HEADS" || "$EXPECTED" != true ) ]]; then
		break
	fi
	sleep "$WAIT"
done

# Prints "ID CONCLUSION BRANCH REPOSITORY" for every pull request run on a head.
runs_on() {
	forge api "repos/$REPO/actions/runs?event=pull_request&head_sha=$1&per_page=$RUN_LIMIT" \
		--jq '.workflow_runs[] | "\(.id) \(.conclusion // "none") \(.head_branch) \(.head_repository.full_name)"'
}

# Scope case folding to the repository comparison, including on Bash 3.2.
same_repository() (
	shopt -s nocasematch
	[[ "$1" == "$REPO" ]]
)

head_error() {
	echo "::error title=release-pr-ci::Failure on $branch at $sha: $1" >&2
}

# Count the whole page, but only a matching run ends the poll.
approve_runs() {
	local row id conclusion run_branch run_repo page_failed=0
	for ((row = 0; row < RUN_LIMIT; row++)); do
		read -r id conclusion run_branch run_repo || break
		if [[ ! "$id" =~ ^[0-9]+$ ]]; then
			head_error "unexpected run ID: $id"
			return 1
		fi
		if [ "$run_branch" != "$branch" ] || ! same_repository "$run_repo"; then
			continue
		fi
		matched=1
		[ "$conclusion" = action_required ] || continue
		if ! forge api --method POST "repos/$REPO/actions/runs/$id/approve" > /dev/null; then
			head_error "could not approve run $id"
			page_failed=1
			continue
		fi
		echo "Approved run $id on $branch at $sha."
	done <<< "$1"
	if ((row == RUN_LIMIT && !run_warned)); then
		echo "::warning title=release-pr-ci limit::Only the first $RUN_LIMIT runs were checked for $branch at $sha. More may be pending." >&2
		run_warned=1
	fi
	return "$page_failed"
}

poll_head() {
	local try runs matched=0 run_warned=0
	if [[ ! "$sha" =~ ^[0-9a-f]{40}$ ]]; then
		head_error "unexpected head"
		return 1
	fi
	for ((try = 1; try <= TRIES; try++)); do
		if runs="$(runs_on "$sha")"; then
			if [ -n "$runs" ]; then
				approve_runs "$runs" || return 1
				((matched)) && return 0
			fi
		elif ((try == TRIES)); then
			head_error "could not list runs after $TRIES tries"
			return 1
		fi
		if [ "$try" -lt "$TRIES" ]; then
			sleep "$WAIT" || return 1
		fi
	done
	echo "::notice title=release-pr-ci late run::no pull request run on $branch at $sha after $TRIES tries; none approved here, the next release-please run approves one still waiting"
}

for ((head = 0; head < PR_LIMIT; head++)); do
	read -r branch sha || break
	[ -n "$branch" ] || break
	poll_head || failed=1
done <<< "$HEADS"

if [ -n "$missing" ]; then
	echo "error: missing release branches after $try tries: $missing" >&2
	exit 1
fi
if [ -z "$HEADS" ]; then
	if [ "$EXPECTED" = true ]; then
		echo "error: release-please reported a pull request, none listed after $try tries" >&2
		exit 1
	fi
	echo "No open release pull request."
fi
exit "$failed"
