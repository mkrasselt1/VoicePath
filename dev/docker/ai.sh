#!/usr/bin/env bash
# =====================================================================
# Lokale KI für den Testaufbau, nur CPU, alles auf 127.0.0.1:
#   vp-llm       llama.cpp-Server, Qwen2.5-3B (Q4), OpenAI-kompatibel :8081
#   vp-speaches  faster-whisper (STT) + Piper (TTS, deutsche Stimme) :8000
#   bash dev/docker/ai.sh up | down
# Danach dev/docker/ai.env.example nach /etc/voicepath/ai.env im Container
# übernehmen (run.sh macht das beim ersten "up", wenn dev/docker/ai.env existiert).
# Platzbedarf: ca. 4,5 GB Images + 2,5 GB Modelle.
# GPU (NVIDIA): Image llama.cpp:server-cuda und speaches:latest-cuda mit --gpus all,
# braucht nvidia-container-toolkit. AMD BC-250: llama.cpp:server-vulkan mit --device /dev/dri.
# =====================================================================
set -euo pipefail
STT_MODEL="${VP_STT_MODEL:-Systran/faster-whisper-small}"
TTS_MODEL="${VP_TTS_MODEL:-speaches-ai/piper-de_DE-thorsten-medium}"
case "${1:-up}" in
  up)
    docker container inspect vp-llm >/dev/null 2>&1 || docker run -d --name vp-llm --restart unless-stopped --network host \
      -v vp-llm-models:/root/.cache ghcr.io/ggml-org/llama.cpp:server \
      --host 127.0.0.1 --port 8081 -hf Qwen/Qwen2.5-3B-Instruct-GGUF:Q4_K_M -c 8192 -t "$(nproc --ignore=2)" --alias qwen2.5-3b
    docker container inspect vp-speaches >/dev/null 2>&1 || docker run -d --name vp-speaches --restart unless-stopped --network host \
      -e UVICORN_HOST=127.0.0.1 -e UVICORN_PORT=8000 \
      -v vp-speaches-cache:/home/ubuntu/.cache/huggingface/hub ghcr.io/speaches-ai/speaches:latest-cpu
    docker start vp-llm vp-speaches >/dev/null
    until curl -sf localhost:8000/health >/dev/null; do sleep 2; done
    curl -sf -X POST "localhost:8000/v1/models/$STT_MODEL" >/dev/null || true
    curl -sf -X POST "localhost:8000/v1/models/$TTS_MODEL" >/dev/null || true
    echo "Warte auf das Sprachmodell (erster Start lädt ca. 2 GB) ..."
    until curl -sf localhost:8081/health >/dev/null; do sleep 5; done
    echo "KI bereit: Chat :8081, STT/TTS :8000";;
  down) docker rm -f vp-llm vp-speaches;;
  *) echo "Aufruf: $0 up|down" >&2; exit 2;;
esac
