#!/usr/bin/env bash
# Publishes gradle/widget-collateral to the `maven` branch, which GitHub serves to every product as a
# plain Maven repository, with no token and no account. A published version never changes: raise
# `version` in build.gradle.kts to release a new one.
#
#   scripts/publish-gradle-plugins.sh <git remote URL or path>
set -euo pipefail
remote=${1:?Give the git remote that holds the maven branch}
plugin=$(cd "$(dirname "$0")/../gradle/widget-collateral" && pwd)
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$plugin/build.gradle.kts")
[ -n "$version" ] || { echo "No version in $plugin/build.gradle.kts" >&2; exit 1; }
repository=$(mktemp -d)
trap 'rm -rf "$repository"' EXIT

if [ -n "$(git ls-remote --heads "$remote" maven)" ]; then
  git clone --quiet --depth 1 --branch maven "$remote" "$repository"
else
  git init --quiet --initial-branch maven "$repository"
  git -C "$repository" remote add origin "$remote"
fi
if [ -d "$repository/studio/hypertext/widget-collateral/$version" ]; then
  echo "widget-collateral $version is already published"
  exit 0
fi

"$plugin/gradlew" --project-dir "$plugin" --console plain "-Pstudio.maven=$repository" publishAllPublicationsToStudioRepository
git -C "$repository" add --all
git -C "$repository" -c user.name='github-actions[bot]' \
  -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
  commit --quiet --message "Publish widget-collateral $version"
git -C "$repository" push --quiet origin maven
echo "Published widget-collateral $version"
