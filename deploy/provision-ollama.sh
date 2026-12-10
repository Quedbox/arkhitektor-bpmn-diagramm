#!/usr/bin/env bash
# Pull a selected Ollama model into the volume before starting the isolated stack.
set -euo pipefail
: "${OLLAMA_MODEL:?Set OLLAMA_MODEL to the exact local model tag}"
volume=bpmn_portfolio_ollama
container="bpmn-ollama-provision-$$"
docker volume create "$volume" >/dev/null
docker run --rm -d --name "$container" -v "$volume:/root/.ollama" ollama/ollama:latest serve >/dev/null
trap 'docker stop "$container" >/dev/null' EXIT
ready=false
for _ in $(seq 1 30); do
  if docker exec "$container" ollama list >/dev/null 2>&1; then ready=true; break; fi
  sleep 1
done
if [[ "$ready" != true ]]; then
  echo 'Temporary Ollama server did not become ready' >&2
  exit 1
fi
docker exec "$container" ollama pull "$OLLAMA_MODEL"
docker exec "$container" ollama show "$OLLAMA_MODEL" >/dev/null
echo "Model $OLLAMA_MODEL is present in $volume"
