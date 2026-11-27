#!/usr/bin/env bash
# Local VLM bake-off (bench_finder/vlm_eval.py): Inkling 2 Mini (llama-server) and
# qwen3-vl:8b (Ollama) on the same Amsterdam benches. Waits for a PID first if given.
set -u
cd "$(dirname "$0")/.."
WAIT_PID="${1:-}"
if [ -n "$WAIT_PID" ]; then while kill -0 "$WAIT_PID" 2>/dev/null; do sleep 60; done; fi
GGUF="$HOME/models/Inkling-2-Mini-GGUF"
until grep -q ALLDONE "$HOME/models/inkling_download.log" 2>/dev/null; do sleep 60; done

echo "== inkling $(date '+%F %T')"
llama-server -m "$GGUF/Inkling-2-Mini-UD-Q4_K_XL.gguf" --mmproj "$GGUF/mmproj-F16.gguf" \
  --alias local --ctx-size 16384 -np 1 --jinja --host 127.0.0.1 --port 8080 \
  > data/vlm_eval_llama_server.log 2>&1 &
SERVER=$!
until curl -sf http://127.0.0.1:8080/health >/dev/null; do sleep 5; kill -0 $SERVER || exit 1; done
uv run python -m bench_finder.vlm_eval run --url http://127.0.0.1:8080/v1 --tag inkling2mini
kill $SERVER

echo "== qwen3-vl-instruct $(date '+%F %T')"
ollama serve > data/vlm_eval_ollama.log 2>&1 &
OLLAMA=$!
sleep 10
uv run python -m bench_finder.vlm_eval run --url http://127.0.0.1:11434/v1 --model qwen3-vl:8b-instruct --tag qwen3vl8b-instruct
kill $OLLAMA

echo "== score $(date '+%F %T')"
uv run python -m bench_finder.vlm_eval score | tee data/vlm_eval/score.json
