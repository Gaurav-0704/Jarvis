#!/usr/bin/env bash
# Fetch the local embedding model (Phase 13.1b, ADR 0046) into the laptop's
# model folder, outside git, and check every file against its pinned SHA-256.
# Run once in WSL (it needs the network; the sidecar never does):
#   bash infra/embedder/fetch-models.sh             # the shipped model
#   bash infra/embedder/fetch-models.sh minilm-l12  # the other D4 candidate
# Writes to $JARVIS_MODELS_DIR/embedder (default ~/.jarvis/models/embedder).
# Files that already match are kept; a file that doesn't match is refused
# and removed.
set -euo pipefail
cd "$(dirname "$0")"
DIR=${JARVIS_MODELS_DIR:-$HOME/.jarvis/models}/embedder
NAME=${1:-e5-small}
case "$NAME" in
  e5-small) REPO=intfloat/multilingual-e5-small; COMMIT=614241f622f53c4eeff9890bdc4f31cfecc418b3 ;;
  minilm-l12) REPO=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2; COMMIT=e8f8c211226b894fcb81acc59f3b34ba3efd5f42 ;;
  *) echo "unknown model: $NAME (e5-small or minilm-l12)" >&2; exit 1 ;;
esac

case "$DIR" in
  /mnt/*) echo "refusing: $DIR is on a Windows drive; use a folder inside WSL" >&2; exit 1 ;;
esac
command -v curl >/dev/null || { echo "curl not found" >&2; exit 1; }
# Every file pinned for this model, from models.sha256.
mapfile -t FILES < <(awk -v p="$NAME/" '!/^#/ && index($2, p) == 1 { print substr($2, length(p) + 1) }' models.sha256)
[ "${#FILES[@]}" -gt 0 ] || { echo "no pinned files for $NAME" >&2; exit 1; }
mkdir -p "$DIR/$NAME/onnx" "$DIR/$NAME/1_Pooling"
# A previous run left the folder read-only: writable again while fetching
# (a pin bump), read-only again at the end. A failed download leaves nothing.
chmod -R u+w "$DIR/$NAME"
trap 'find "$DIR/$NAME" -name "*.partial" -delete' EXIT

expected() { # the pinned hash for a path, from models.sha256
  awk -v p="$NAME/$1" '$2 == p { print $1 }' models.sha256
}
for f in "${FILES[@]}"; do
  want=$(expected "$f")
  out="$DIR/$NAME/$f"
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
chmod -R a-w "$DIR/$NAME"
echo "model ready in $DIR/$NAME (read-only)"
