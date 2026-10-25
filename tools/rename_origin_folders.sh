#!/usr/bin/env bash
# Rename origin folders: @Xtras -> @Xtra and @Releases -> @Release.
#
# Only folders directly under a game folder are touched (ROOT/<game>/@Xtras).
# A rename is skipped if the new name already exists. Dry run unless --apply is given.
#
# Usage:
#   tools/rename_origin_folders.sh ROOT...            # show what would change
#   tools/rename_origin_folders.sh --apply ROOT...    # rename for real
#
# Example (Git Bash on Windows): tools/rename_origin_folders.sh /d/Games_P2P
set -euo pipefail

apply=0
if [[ "${1:-}" == "--apply" ]]; then
    apply=1
    shift
fi
if [[ $# -lt 1 ]]; then
    echo "Usage: $0 [--apply] ROOT..." >&2
    exit 1
fi

declare -A RENAMES=( ["@Xtras"]="@Xtra" ["@Releases"]="@Release" )
changed=0
skipped=0

for root in "$@"; do
    if [[ ! -d "$root" ]]; then
        echo "Not a folder: $root" >&2
        exit 1
    fi
    for old in "${!RENAMES[@]}"; do
        new="${RENAMES[$old]}"
        while IFS= read -r -d '' dir; do
            target="$(dirname "$dir")/$new"
            if [[ -e "$target" ]]; then
                echo "SKIP (already exists): $target"
                skipped=$((skipped + 1))
            elif (( apply )); then
                mv -- "$dir" "$target"
                echo "renamed: $dir -> $new"
                changed=$((changed + 1))
            else
                echo "would rename: $dir -> $new"
                changed=$((changed + 1))
            fi
        done < <(find "$root" -mindepth 2 -maxdepth 2 -type d -name "$old" -print0)
    done
done

if (( apply )); then
    echo "Done: $changed renamed, $skipped skipped."
else
    echo "Dry run: $changed would be renamed, $skipped skipped. Add --apply to do it."
fi
