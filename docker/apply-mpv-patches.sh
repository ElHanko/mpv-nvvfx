#!/bin/sh
set -eu

source_dir="$1"
patch_dir="$(cd "$2" && pwd)"

while IFS= read -r patch; do
    printf 'Applying %s\n' "$patch"
    git -C "$source_dir" apply --index --whitespace=error-all "$patch_dir/$patch"
done < "$patch_dir/series"
