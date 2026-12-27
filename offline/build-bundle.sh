#!/usr/bin/env bash
# Run on the INTERNET-CONNECTED PC. Produces a self-contained bundle for the
# air-gapped site: every container image, the bge-m3 embedding model, the Docling
# document-layout models, optional
# self-hosted LLM weights, the mcp-remote client for Claude Desktop, and this
# repo. Nothing in the bundle needs the internet at install or run time.
#
#   offline/build-bundle.sh [--out DIR] [--llm HF_REPO_ID] [--platform linux/amd64] [--no-knowledge-pack]
#
# The knowledge pack (vendor docs + RFCs, repo Mamba-Knowledge) comes from MAMBA_KNOWLEDGE_PACK: a local
# checkout, or a git URL (default https://github.com/TeleportYT/Mamba-Knowledge.git, cloned with your git
# credentials) at MAMBA_KNOWLEDGE_REF (default main). Its SHA256SUMS.txt is verified before it is shipped.
#
# --llm is only for the optional docker-compose.llm.yml (self-hosted vLLM). The
# default deployment uses your existing on-prem AI API and needs no weights.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="${MAMBA_VERSION:-0.2.0}"
OUT="$ROOT/dist/mamba-brain-$VERSION-offline"
LLM=""
PLATFORM="linux/amd64"
PACK="${MAMBA_KNOWLEDGE_PACK:-https://github.com/TeleportYT/Mamba-Knowledge.git}"
PACK_REF="${MAMBA_KNOWLEDGE_REF:-main}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) OUT="$2"; shift 2 ;;
    --llm) LLM="$2"; shift 2 ;;
    --platform) PLATFORM="$2"; shift 2 ;;
    --no-knowledge-pack) PACK=""; shift ;;
    *) echo "unknown arg $1"; exit 2 ;;
  esac
done
need() { command -v "$1" >/dev/null || { echo "missing: $1"; exit 1; }; }
need docker; need python3; need npm; need sha256sum
mkdir -p "$OUT"/{images,models,clients}
OUT="$(cd "$OUT" && pwd)"  # absolute: docker -v needs it (a relative --out was taken as a volume name)

echo "==> 1/5 building Mamba images ($PLATFORM, INSTALL_ML=true)"
export DOCKER_DEFAULT_PLATFORM="$PLATFORM" MAMBA_VERSION="$VERSION" INSTALL_ML=true
docker compose -f "$ROOT/docker-compose.yml" build

echo "==> 2/5 pulling third-party images"
THIRD_PARTY=$(docker compose -f "$ROOT/docker-compose.yml" config --images | grep -v '^mamba-brain/')
[[ -n "$LLM" ]] && THIRD_PARTY="$THIRD_PARTY $(docker compose -f "$ROOT/docker-compose.yml" -f "$ROOT/docker-compose.llm.yml" config --images | grep vllm)"
for img in $THIRD_PARTY; do docker pull --platform "$PLATFORM" "$img"; done
ALL="mamba-brain/backend:$VERSION mamba-brain/frontend:$VERSION $THIRD_PARTY"
echo "$ALL" | tr ' ' '\n' > "$OUT/images/IMAGES.txt"
echo "$PLATFORM" > "$OUT/images/PLATFORM.txt"

echo "==> saving images (this takes a while)"
SAVE_ARGS=()
docker save --help 2>/dev/null | grep -q -- '--platform' && SAVE_ARGS=(--platform "$PLATFORM")
# shellcheck disable=SC2086
docker save "${SAVE_ARGS[@]}" $ALL | gzip -1 > "$OUT/images/mamba-images.tar.gz"

# An Apple Silicon Mac defaults to arm64, and with Docker Desktop's containerd store
# `docker image inspect` shows the host's variant even when amd64 was pulled. So check
# what is actually INSIDE the saved archive, and refuse to ship anything else.
echo "==> verifying architectures inside the archive (want $PLATFORM)"
python3 "$ROOT/offline/check-archive-arch.py" "$OUT/images/mamba-images.tar.gz" "$PLATFORM"

echo "==> 3/5 downloading models"
python3 -m venv "$OUT/.dl-venv" && "$OUT/.dl-venv/bin/pip" -q install "huggingface_hub>=0.26"
"$OUT/.dl-venv/bin/python" - "$OUT/models" "$LLM" <<'PY'
import sys
from huggingface_hub import snapshot_download
out, llm = sys.argv[1], sys.argv[2]
snapshot_download("BAAI/bge-m3", local_dir=f"{out}/bge-m3",
                  allow_patterns=["*.json", "*.txt", "*.model", "pytorch_model.bin", "*.safetensors",
                                  "1_Pooling/*", "sentencepiece*"],
                  ignore_patterns=["onnx/*", "imgs/*", "colbert_linear.pt", "sparse_linear.pt"])
if llm:
    snapshot_download(llm, local_dir=f"{out}/llm", ignore_patterns=["*.pth", "original/*"])
PY
rm -rf "$OUT/.dl-venv"
# Docling's layout/table/OCR models, fetched by the backend image itself so they match its Docling version.
mkdir -p "$OUT/models/docling"
docker run --rm --platform "$PLATFORM" -u "$(id -u):$(id -g)" -e HF_HUB_OFFLINE=0 -e TRANSFORMERS_OFFLINE=0 \
  -e HOME=/tmp -e HF_HOME=/tmp/hf -v "$OUT/models/docling:/out" "mamba-brain/backend:$VERSION" \
  python -m app.ingestion.docling_parser --download /out
[[ -n "$(ls -A "$OUT/models/docling")" ]] || { echo "Docling model download produced nothing"; exit 1; }
du -sh "$OUT/models/docling"

echo "==> 4/5 client tools for teammates' PCs"
(cd "$OUT/clients" && npm pack mcp-remote >/dev/null && ls)
cp -r "$ROOT/client-hooks" "$OUT/clients/"

echo "==> knowledge pack"
if [[ -n "$PACK" ]]; then
  PACK_TMP="$(mktemp -d)"
  if [[ -d "$PACK" ]]; then
    git -C "$PACK" archive --format=tar "$PACK_REF" | tar -x -C "$PACK_TMP"
  else
    git clone -q --depth 1 --branch "$PACK_REF" "$PACK" "$PACK_TMP/repo"
    git -C "$PACK_TMP/repo" archive --format=tar HEAD | tar -x -C "$PACK_TMP" && rm -rf "$PACK_TMP/repo"
  fi
  (cd "$PACK_TMP" && sha256sum -c --quiet SHA256SUMS.txt) || { echo "knowledge pack: SHA256SUMS.txt mismatch"; exit 1; }
  rm -rf "$OUT/knowledge-pack" && mv "$PACK_TMP" "$OUT/knowledge-pack" && chmod -R a+rX "$OUT/knowledge-pack"
  echo "   $(find "$OUT/knowledge-pack" -type f \( -name '*.md' -o -name '*.pdf' \) | wc -l) documents"
else
  echo "   skipped (--no-knowledge-pack): The Watcher will only know the team's own documents"
fi

echo "==> 5/5 source + checksums"
git -C "$ROOT" archive --format=tar.gz --prefix=mamba-brain/ -o "$OUT/mamba-brain-src.tar.gz" HEAD
cp "$ROOT/offline/install.sh" "$ROOT/offline/install.ps1" "$ROOT/offline/preflight.sh" "$ROOT/docs/SYSTEM-CHECK.md" "$OUT/"
(cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
du -sh "$OUT"
echo "Bundle ready: $OUT   -> copy it to the air-gapped host and run ./install.sh"
