#!/bin/sh
set -e

# The image has no configuration of its own: the server mounts it as .env.local (see the Dockerfile), and Next.js
# would start without API_SERVER and the keys if it couldn't read it.
if [ ! -r ./.env.local ]; then
  printf >&2 'Cannot read /app/.env.local as UID:GID %s:%s: mount the storefront configuration there\n' \
    "$(id -u)" "$(id -g)"
  exit 1
fi

# Check existing directories before copying or pruning anything in the nginx asset mount.
if [ -d ./.docker ]; then
  blocked_dir=$(find ./.docker -type d \( ! -readable -o ! -writable -o ! -executable \) -print -quit)
  if [ -n "$blocked_dir" ]; then
    printf >&2 'Cannot sync assets in %s as UID:GID %s:%s (directory mode and owner: %s)\n' \
      "$blocked_dir" "$(id -u)" "$(id -g)" "$(stat -c '%a %u:%g' "$blocked_dir")"
    exit 1
  fi
fi

# Copy a build's files into .docker/, where nginx serves them from, over the previous build's instead of emptying
# the folder first: a file both builds have, such as unavailable.html (nginx's page for when this container is
# down), never disappears. Then delete what this build doesn't have. _next/static keeps older builds, see below.
# If the copy fails, e.g. because a file became a folder, fall back to replacing the folder as a whole.
sync() { # $1: the source, $2: its copy in .docker/
  if mkdir -p "$2" && cp -a "$1/." "$2/"; then
    (cd "$2" && find . ! -type d) | while IFS= read -r f; do
      [ -e "$1/$f" ] || [ -L "$1/$f" ] || rm -f "$2/$f"
    done
    find "$2" -mindepth 1 -type d -empty -delete
  else
    rm -rf "$2"
    cp -a "$1" "$2"
  fi
}

# The builds' code in _next/static is kept for a while after a deploy: a tab opened before it runs the previous build,
# which loads some of its files only when they are needed. A file name is its content's hash, so builds don't overwrite
# each other's files. .docker/builds/ lists the files of each build that may still run in a tab, as <BUILD_ID>.files,
# and names the running build in `current`. A replaced build's list is touched at the deploy that replaces it, so its
# age is the time since it stopped running, however long it ran; after STATIC_KEEP_DAYS the list goes, and with it
# the files that no other list has. Error pages reload a tab whose code is gone (src/lib/lazy.ts).
STATIC_KEEP_DAYS=30

sync_static() {
  builds=./.docker/builds
  build_id=$(cat ./.next/BUILD_ID)
  mkdir -p "$builds" ./.docker/static
  rm -f "$builds"/*.tmp

  previous=$(cat "$builds/current" 2>/dev/null || true)
  if [ -z "$previous" ]; then
    # The first start with build lists: the files already there are the replaced build's
    (cd ./.docker/static && find . ! -type d) > "$builds/legacy.tmp"
    mv "$builds/legacy.tmp" "$builds/legacy.files"
  elif [ "$previous" != "$build_id" ] && [ -f "$builds/$previous.files" ]; then
    touch "$builds/$previous.files"
  fi
  (cd ./.next/static && find . ! -type d) > "$builds/$build_id.tmp"
  mv "$builds/$build_id.tmp" "$builds/$build_id.files"
  printf '%s\n' "$build_id" > "$builds/current.tmp"
  mv "$builds/current.tmp" "$builds/current"
  find "$builds" -type f -name '*.files' ! -name "$build_id.files" -mtime +"$STATIC_KEEP_DAYS" -delete

  # If the copy fails, e.g. because a file became a folder, the folder is replaced as a whole, without older builds
  if ! cp -a ./.next/static/. ./.docker/static/; then
    rm -rf ./.docker/static
    cp -a ./.next/static ./.docker/static
  fi
  LC_ALL=C sort -u "$builds"/*.files > "$builds/kept.tmp"
  (cd ./.docker/static && find . ! -type d) | LC_ALL=C sort | LC_ALL=C comm -23 - "$builds/kept.tmp" |
    while IFS= read -r f; do
      rm -f "./.docker/static/$f"
    done
  rm -f "$builds/kept.tmp"
  find ./.docker/static -mindepth 1 -type d -empty -delete
}

sync_static
sync ./public ./.docker/public
find ./.docker/ -mindepth 1 -maxdepth 1 ! -name static ! -name public ! -name builds -exec rm -rf {} +

# exec replaces the shell, so the signals of docker stop reach node and Next shuts down cleanly
exec node ./server.js
