#!/usr/bin/env bash
# Render Markdown release notes with git-cliff (configured in pyproject.toml).
#
#   scripts/release_notes.sh             unreleased changes since the last final release
#   scripts/release_notes.sh vX.Y.Z      notes for a final release, from the previous final
#   scripts/release_notes.sh vX.Y.ZrcN   notes for a release candidate, from the previous tag
#
# git-cliff alone gets two cases wrong, which this wrapper handles: a final tag on the
# same commit as its last rc (git-cliff sees the rc tag and reports "Unreleased"), and
# the compare link (git-cliff takes the newest tag in the repo, not the previous one).
set -euo pipefail

tag="${1:-}"
repo="${GITHUB_REPOSITORY:-gledi-ai/cybrentq}"
rc_pattern='rc\.?[0-9]+$'

if [[ -n "$tag" && "$tag" =~ $rc_pattern ]]; then
  prev="$(git describe --tags --abbrev=0 "${tag}^" 2>/dev/null || true)"
  ignore='^$'
else
  prev="$(git describe --tags --abbrev=0 --exclude='*rc*' "${tag:-HEAD}${tag:+^}" 2>/dev/null || true)"
  ignore="$rc_pattern"
fi
if [[ -z "$prev" ]]; then
  echo "error: no earlier release tag found before ${tag:-HEAD}" >&2
  exit 1
fi

args=(--ignore-tags="$ignore")
[[ -n "$tag" ]] && args+=(--tag "$tag")
args+=("${prev}..${tag:-HEAD}")

# --tag on an existing tag logs a harmless "already a tag" warning.
RUST_LOG=error "${UV:-uv}" run --quiet --locked --only-group release git-cliff "${args[@]}"

if [[ -n "$tag" ]]; then
  printf '**Full changelog**: https://github.com/%s/compare/%s...%s\n' "$repo" "$prev" "$tag"
fi
