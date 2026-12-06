#!/bin/sh
# Decide whether a push to main can skip the test and lint jobs (SMANG-50).
#
# The commit's git tree must equal the tree of the head commit of the merged
# PR it came from, and that head commit's "Test (Python 3.14)" and "Lint" check
# runs (created by GitHub Actions) must have succeeded. The head must also
# contain the commit before the merge, so a stale PR base is never trusted. Identical trees run identical checks. Anything
# uncertain (no PR, fetch or API failure, a different tree, a check that is
# missing, running or red) prints tested=false so the checks run.
#
# Needs GH_TOKEN, GITHUB_REPOSITORY, GITHUB_SHA and EVENT; writes tested=... to
# GITHUB_OUTPUT.
set -eu

emit() {
  echo "tested=$1" >>"${GITHUB_OUTPUT:-/dev/stdout}"
  echo "Tree already tested: $1 ($2)"
  exit 0
}

[ "${EVENT:-}" = push ] || emit false "not a push"

tree=$(git rev-parse 'HEAD^{tree}') || emit false "no tree"
heads=$(gh api "repos/$GITHUB_REPOSITORY/commits/$GITHUB_SHA/pulls" \
  --jq '.[] | select(.merged_at != null) | .head.sha' 2>/dev/null) || emit false "PR lookup failed"
[ -n "$heads" ] || emit false "no merged PR for this commit"

# Success only when the check ran at least once and every latest run succeeded.
check_passed() {
  conclusions=$(gh api "repos/$GITHUB_REPOSITORY/commits/$1/check-runs?filter=latest&per_page=100" \
    --jq ".check_runs[] | select(.name == \"$2\" and .app.slug == \"github-actions\") | .conclusion" 2>/dev/null) || return 1
  [ -n "$conclusions" ] || return 1
  ! printf '%s\n' "$conclusions" | grep -qv '^success$'
}

for head in $heads; do
  git fetch -q --depth=100 origin "$head" 2>/dev/null || continue
  [ "$(git rev-parse "$head^{tree}" 2>/dev/null)" = "$tree" ] || continue
  # The head must contain main's previous commit, so its checks ran on the
  # content main now has and not on a stale base that happens to match.
  git merge-base --is-ancestor 'HEAD^' "$head" 2>/dev/null || continue
  if check_passed "$head" 'Test (Python 3.14)' && check_passed "$head" 'Lint'; then
    emit true "tree $tree passed on PR head $head"
  fi
done
emit false "no merged PR head with this tree and green checks"
