#!/bin/sh
# Reuse container images by git tree hash (SMANG-50).
#
# Every pushed image also carries the tag tree-<git tree hash of the built
# commit>. A tree hash identifies the content, so an image built for a PR is
# exactly the image main would build once the PR lands, and a release of a
# commit whose tree main already built needs no rebuild.
#
#   plan     Called by the plan job. Reads IMAGE, TREE, PUSH, CHANNEL and WANTED
#            (matrix JSON of wanted platforms); asks the registry which
#            platforms tree-<TREE> already has and writes matrix (platforms
#            still to build), build (true/false) and reuse (platforms taken from
#            the tree tag) to GITHUB_OUTPUT. Any registry error means "nothing
#            to reuse", so the image is built as before.
#   publish  Called by the merge job. Reads IMAGE, TAGS (newline separated),
#            SHA, TREE, DIGEST_DIR, REUSE and GH_TOKEN; creates the tags from the
#            reused tree image plus the freshly built platform digests, and
#            never moves latest back to an older commit.
set -eu

# One linux/<arch> line per platform the tag has; nothing when it does not exist.
platforms() {
  docker buildx imagetools inspect "$1" --format '{{json .Image}}' 2>/dev/null |
    jq -r 'if has("architecture") then "\(.os)/\(.architecture)" else keys[] end' 2>/dev/null |
    grep '^linux/' || true
}

plan() {
  have=""
  # Pull request builds are the producers of tree tags and always build.
  if [ "$PUSH" = true ] && [ "$CHANNEL" != none ]; then
    have=$(platforms "$IMAGE:tree-$TREE")
  fi
  matrix=$(printf '%s' "$WANTED" |
    jq -c --arg have "$have" '{include: [.include[] | select(.platform as $p | ($have | split("\n") | index($p)) | not)]}')
  reuse=$(printf '%s' "$WANTED" |
    jq -r --arg have "$have" '[.include[] | select(.platform as $p | ($have | split("\n") | index($p))) | .platform] | join(" ")')
  build=true
  [ "$matrix" != '{"include":[]}' ] || build=false
  {
    echo "matrix=$matrix"
    echo "build=$build"
    echo "reuse=$reuse"
  } >>"${GITHUB_OUTPUT:-/dev/stdout}"
  echo "tree-$TREE: reuse='${reuse:-none}', build=$build"
}

publish() {
  src="$IMAGE:tree-$TREE"
  current=$(docker buildx imagetools inspect "$IMAGE:latest" --format '{{json .Image}}' 2>/dev/null |
    jq -r 'if has("config") then . else .["linux/amd64"] end
      | .config.Labels["org.opencontainers.image.revision"] // empty' || true)
  newer=false
  if [ -n "$current" ] && [ "$current" != "$SHA" ] &&
    [ "$(gh api "repos/$GITHUB_REPOSITORY/compare/$SHA...$current" --jq .status 2>/dev/null)" = ahead ]; then
    newer=true
  fi

  digests=""
  for digest in "$DIGEST_DIR"/*; do
    [ -e "$digest" ] || continue
    digests="$digests ${digest##*/}"
  done
  [ -n "$REUSE" ] || [ -n "$digests" ] || { echo "nothing to publish" >&2; exit 1; }

  set --
  first=""
  old_ifs=$IFS
  IFS='
'
  for tag in $TAGS; do
    [ -n "$tag" ] || continue
    if [ "$tag" = "$IMAGE:latest" ] && [ "$newer" = true ]; then
      echo "Skipping $tag: it already points at newer commit $current"
      continue
    fi
    # A tree image that needs no new platform is already complete.
    if [ "$tag" = "$src" ] && [ -z "$digests" ]; then
      continue
    fi
    [ -n "$first" ] || first=$tag
    set -- "$@" -t "$tag"
  done
  IFS=$old_ifs
  if [ "$#" -eq 0 ]; then
    echo "No tags to publish"
    return 0
  fi
  [ -z "$REUSE" ] || set -- "$@" "$src"
  for digest in $digests; do
    set -- "$@" "$IMAGE@sha256:$digest"
  done
  docker buildx imagetools create "$@"
  docker buildx imagetools inspect "$first"
}

case "${1:-}" in
plan) plan ;;
publish) publish ;;
*)
  echo "usage: $0 plan|publish" >&2
  exit 2
  ;;
esac
