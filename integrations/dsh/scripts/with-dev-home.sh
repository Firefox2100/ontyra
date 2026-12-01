#!/usr/bin/env bash
# Run DSH development commands without reading or writing the normal ~/.dsh profile.
set -eu

dev_home=${DSH_DEV_HOME:-"$HOME/workspace/dsh-dev-home"}
normal_home="$HOME/.dsh"

case "$dev_home" in
  "$HOME" | "$normal_home" | "$normal_home"/*)
    echo "refusing unsafe DSH dev home: $dev_home" >&2
    exit 2
    ;;
esac

mkdir -p "$dev_home"
export DSH_HOME="$dev_home"
exec "$@"
