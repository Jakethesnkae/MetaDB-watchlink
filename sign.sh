#!/bin/sh
# Signs the newest :edge image, so that it becomes the next release (.github/workflows/ci.yml). Run it on your own computer.
# The key stays here: never put it, or its password, on GitHub.
set -eu
IMAGE=ghcr.io/jakethesnkae/metadb-watchlink
DIR=$HOME/.watchlink
KEY=$DIR/cosign.key
command -v cosign >/dev/null || { echo "Install cosign first: https://docs.sigstore.dev/cosign/system_config/installation/" >&2; exit 1; }
if [ ! -e "$KEY" ]; then
  (umask 077; mkdir -p "$DIR" && cd "$DIR" && cosign generate-key-pair)
  echo "Made $KEY. Copy it and its password somewhere safe: without them you can't release."
  echo "Now put $DIR/cosign.pub in the repository, and run this again."
  exit 0
fi
# By digest, because :edge can move to another image while you type the password.
digest=$(docker buildx imagetools inspect "$IMAGE:edge" --format '{{.Manifest.Digest}}')
echo "Signing $IMAGE@$digest"
cosign sign --key "$KEY" "$IMAGE@$digest"
echo "Signed. It's released tonight, or right away with: Actions > CI > Run workflow."
