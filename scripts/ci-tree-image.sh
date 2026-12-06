#!/bin/sh
# Reuse container images by git tree hash (SMANG-50).
#
# Every pushed image also carries the tag tree-<git tree hash of the built
# commit>. A tree hash identifies the content, so the image built for a PR head
# is exactly the image main would build once the PR lands with the same tree.
# Releases never reuse: they always build in full to get SBOM, provenance and
# the Trivy scan.
#
#   plan     Called by the plan job. Reads IMAGE, TREE, SHA, PUSH, CHANNEL and
#            WANTED (matrix JSON of wanted platforms); GH_TOKEN and
#            GITHUB_REPOSITORY for main. Resolves tree-<TREE> to a digest and
#            writes matrix (platforms still to build), build (true/false),
#            reuse (platforms taken from the tree image) and reuse_ref
#            (IMAGE@sha256:..., main only) to GITHUB_OUTPUT. On main the digest
#            is accepted only when its revision label is the head commit of the
#            merged PR of SHA (or SHA itself). On a PR, an existing tree image
#            with every wanted platform is not rebuilt or re-tagged. Any
#            registry or API error means "nothing to reuse": build in full.
#   publish  Called by the merge job. Reads IMAGE, TAGS (newline separated),
#            SHA, TREE, DIGEST_DIR, REUSE_REF and GH_TOKEN; creates the tags
#            from the pinned reused digest plus the freshly built platform
#            digests (never re-reading the tag), annotates the index with the
#            commit, and never moves latest back to an older commit.
set -eu

# One linux/<arch> line per platform the reference has; nothing when absent.
platforms() {
  docker buildx imagetools inspect "$1" --format '{{json .Image}}' 2>/dev/null |
    jq -r 'if has("architecture") then "\(.os)/\(.architecture)" else keys[] end' 2>/dev/null |
    grep '^linux/' || true
}

# Revision label of the (first) image behind a reference.
revision() {
  docker buildx imagetools inspect "$1" --format '{{json .Image}}' 2>/dev/null |
    jq -r 'if has("config") then . else .["linux/amd64"] end
      | .config.Labels["org.opencontainers.image.revision"] // empty' 2>/dev/null || true
}

# True when $1 is SHA itself or the head commit of a merged PR of SHA.
trusted_revision() {
  [ -n "$1" ] || return 1
  [ "$1" != "$SHA" ] || return 0
  heads=$(gh api "repos/$GITHUB_REPOSITORY/commits/$SHA/pulls" \
    --jq '.[] | select(.merged_at != null) | .head.sha' 2>/dev/null) || return 1
  printf '%s\n' "$heads" | grep -qx "$1"
}

plan() {
  have=""
  ref=""
  if [ "$PUSH" = true ] && { [ "$CHANNEL" = main ] || [ "$CHANNEL" = none ]; }; then
    digest=$(docker buildx imagetools inspect "$IMAGE:tree-$TREE" --format '{{json .Manifest}}' 2>/dev/null |
      jq -r '.digest // empty' 2>/dev/null || true)
    if [ -n "$digest" ]; then
      ref="$IMAGE@$digest"
      have=$(platforms "$ref")
      if [ "$CHANNEL" = main ] && ! trusted_revision "$(revision "$ref")"; then
        echo "tree-$TREE revision is not the merged PR head of $SHA: not reusing"
        have=""
      fi
    fi
  fi
  [ -n "$have" ] || ref=""
  # Only main consumes the pinned digest; a PR just avoids a duplicate build.
  [ "$CHANNEL" = main ] || ref=""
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
    echo "reuse_ref=$ref"
  } >>"${GITHUB_OUTPUT:-/dev/stdout}"
  echo "tree-$TREE: reuse='${reuse:-none}' ref='${ref:-none}' build=$build"
}

# Commit that :latest points at: index annotation first, config label second.
latest_revision() {
  rev=$(docker buildx imagetools inspect --raw "$IMAGE:latest" 2>/dev/null |
    jq -r '.annotations["org.opencontainers.image.revision"] // empty' 2>/dev/null || true)
  [ -n "$rev" ] || rev=$(revision "$IMAGE:latest")
  printf '%s' "$rev"
}

publish() {
  tree_tag="$IMAGE:tree-$TREE"
  current=$(latest_revision)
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

  set --
  old_ifs=$IFS
  IFS='
'
  for tag in $TAGS; do
    [ -n "$tag" ] || continue
    if [ "$tag" = "$IMAGE:latest" ] && [ "$newer" = true ]; then
      echo "Skipping $tag: it already points at newer commit $current"
      continue
    fi
    # Without a new platform the existing tree image is already complete.
    if [ "$tag" = "$tree_tag" ] && [ -z "$digests" ]; then
      continue
    fi
    set -- "$@" -t "$tag"
    first=$tag
  done
  IFS=$old_ifs
  if [ "$#" -eq 0 ]; then
    echo "No tags to publish"
    return 0
  fi
  set -- "$@" --annotation "index:org.opencontainers.image.revision=$SHA"
  [ -z "${REUSE_REF:-}" ] || set -- "$@" "$REUSE_REF"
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
