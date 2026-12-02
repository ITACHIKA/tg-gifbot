#!/usr/bin/env bash
set -euo pipefail
root="$(cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$root"
platform="linux/amd64"
if test "$#" -ge 1; then platform="$1"; fi
case "$platform" in linux/amd64|linux/arm64) ;; *) printf '%s\n' 'Use linux/amd64 or linux/arm64.' >&2; exit 2 ;; esac
tag=tg-gifbot:0.1.0
output_dir="$root/dist"
mkdir -p "$output_dir"
archive_name="tg-gifbot-$(printf '%s' "$platform" | tr / -).tar"
docker buildx build --platform "$platform" --load --tag "$tag" .
docker image save --output "$output_dir/$archive_name" "$tag"
cd "$output_dir"
sha256sum "$archive_name" > "$archive_name.sha256"
printf 'Exported %s\n' "$output_dir/$archive_name"
