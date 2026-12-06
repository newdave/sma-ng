#!/bin/sh
# Delete stale tree-<hash> image versions from GHCR (SMANG-50).
#
# Every PR build pushes tree-<hash>. A package version is deleted only when
# every tag on it starts with tree- (so nothing also tagged latest, main, sha-,
# a semver or a cache tag is touched) and it was last updated more than
# MAX_AGE_DAYS ago (default 14). DRY_RUN=true only lists them.
#
# Needs GH_TOKEN with packages: write, GITHUB_REPOSITORY (owner/name). The
# package is the repository name; user and organisation owners are both tried.
set -eu

days=${MAX_AGE_DAYS:-14}
owner=${GITHUB_REPOSITORY%%/*}
package=${GITHUB_REPOSITORY#*/}
cutoff=$(date -u -d "$days days ago" +%Y-%m-%dT%H:%M:%SZ)

base=""
for kind in orgs users; do
  if gh api "$kind/$owner/packages/container/$package" >/dev/null 2>&1; then
    base="$kind/$owner/packages/container/$package"
    break
  fi
done
[ -n "$base" ] || {
  echo "package $owner/$package not found" >&2
  exit 1
}

ids=$(gh api --paginate "$base/versions?per_page=100" --jq \
  ".[] | select((.metadata.container.tags | length) > 0
    and (.metadata.container.tags | all(startswith(\"tree-\")))
    and .updated_at < \"$cutoff\") | .id")

count=0
for id in $ids; do
  count=$((count + 1))
  if [ "${DRY_RUN:-false}" = true ]; then
    echo "would delete version $id"
  else
    gh api -X DELETE "$base/versions/$id" >/dev/null
    echo "deleted version $id"
  fi
done
echo "tree-* versions older than $days days: $count"
