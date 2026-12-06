#!/usr/bin/env bash
# Fetch the local redaction model (#155, ADR 0033) into the laptop's model
# folder, outside git, and check every file against its pinned SHA-256.
# Run once in WSL (it needs the network; the sidecar never does):
#   bash infra/redactor/fetch-model.sh
# Writes to $JARVIS_MODELS_DIR (default ~/.jarvis/models). Files that already
# match are kept; a file that doesn't match is refused and removed.
set -euo pipefail
cd "$(dirname "$0")"
DIR=${JARVIS_MODELS_DIR:-$HOME/.jarvis/models}
REPO=knowledgator/gliner-pii-edge-v1.0
COMMIT=9b7f39b0a2da971a5beea78d35f1539d4009c891
FILES=(onnx/model_quint8.onnx tokenizer.json gliner_config.json)

case "$DIR" in
  /mnt/*) echo "refusing: $DIR is on a Windows drive; use a folder inside WSL" >&2; exit 1 ;;
esac
command -v curl >/dev/null || { echo "curl not found" >&2; exit 1; }
mkdir -p "$DIR/gliner-pii-edge/onnx"
# A previous run left the folder read-only: writable again while fetching
# (a pin bump), read-only again at the end. A failed download leaves nothing.
chmod -R u+w "$DIR/gliner-pii-edge"
trap 'rm -f "$DIR"/gliner-pii-edge/*.partial "$DIR"/gliner-pii-edge/onnx/*.partial' EXIT

expected() { # the pinned hash for a path, from models.sha256
  awk -v p="gliner-pii-edge/$1" '$2 == p { print $1 }' models.sha256
}
for f in "${FILES[@]}"; do
  want=$(expected "$f")
  [ -n "$want" ] || { echo "no pinned hash for $f" >&2; exit 1; }
  out="$DIR/gliner-pii-edge/$f"
  if [ -f "$out" ] && [ "$(sha256sum "$out" | cut -d' ' -f1)" = "$want" ]; then
    echo "kept $f"
    continue
  fi
  tmp="$out.partial"
  curl -sSfL --proto '=https' --tlsv1.2 -o "$tmp" \
    "https://huggingface.co/$REPO/resolve/$COMMIT/$f"
  got=$(sha256sum "$tmp" | cut -d' ' -f1)
  if [ "$got" != "$want" ]; then
    rm -f "$tmp"
    echo "refused $f: its SHA-256 doesn't match the pinned value" >&2
    exit 1
  fi
  mv "$tmp" "$out"
  echo "fetched $f"
done
chmod -R a-w "$DIR/gliner-pii-edge"
echo "model ready in $DIR/gliner-pii-edge (read-only)"
