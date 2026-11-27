#!/usr/bin/env bash
# Utrecht, entirely local and free: no LLM (Claude, Gemini), no paid API (no
# Google geocoding or Static API). Runs in the Amsterdam database (data/benches.db):
# Utrecht benches continue Amsterdam's ids, and every step is scoped to the
# Utrecht box (BENCH_CITY=utrecht), so Amsterdam rows are left alone. Only one
# job may write to SQLite at a time: the script waits for other pipeline jobs.
#
#   scripts/utrecht_local.sh                 # the whole city (resumes where it stopped)
#   scripts/utrecht_local.sh --limit 30      # a trial on the 30 benches nearest the centre
#   scripts/utrecht_local.sh --fresh         # forget which steps finished, run them all again
#
# Free sources only: OSM (Overpass), PDOK Locatieserver (addresses), Google and
# Apple panoramas via the `streetlevel` library (the same unofficial, unbilled
# endpoints the Amsterdam run used), YOLO + SAM 3 on this machine, and an
# optional local Ollama model for the occlusion check.
#
# Needs: uv, models/sam3.pt (gated on Hugging Face: request access at
# https://huggingface.co/facebook/sam3), ~10 GB disk per 1,000 benches.
# Output: Utrecht rows in data/benches.db, images in images/, and Utrecht's site
# data in dist-data-utrecht/ (not uploaded: an upload would replace Amsterdam's
# live data). The db is backed up to ~/bench_finder_backups first.
#
# Each step leaves data/utrecht_steps/<step>.done; a re-run skips finished steps.
# Log: data/utrecht.log.
set -euo pipefail
cd "$(dirname "$0")/.."

LIMIT=""
FRESH=0
while [ $# -gt 0 ]; do
  case "$1" in
    --limit) LIMIT="$2"; shift 2 ;;
    --fresh) FRESH=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

export BENCH_CITY=utrecht
export DATABASE_PATH=data/benches.db
export IMAGES_DIR=images
# No API keys: anything that would call a paid API fails instead of spending.
unset GOOGLE_MAPS_API_KEY ANTHROPIC_API_KEY OPENROUTER_API_KEY GEMINI_API_KEY GOOGLE_API_KEY ROBOFLOW_API_KEY
export GOOGLE_MAPS_API_KEY=""

STEPS=data/utrecht_steps
LOG=data/utrecht.log
OUT=dist-data-utrecht
mkdir -p data models "$STEPS"
[ "$FRESH" = 1 ] && rm -f "$STEPS"/*.done
exec > >(tee -a "$LOG") 2>&1

quiet() { grep -v -i "warn\|term.image\|readthedocs\|terminal\|ghostty" || true; }
step() {  # step NAME COMMAND...: run once, mark done
  local name="$1"; shift
  if [ -f "$STEPS/$name.done" ]; then echo "== $name: done earlier, skipped"; return; fi
  echo "== $name $(date '+%F %T')"
  "$@" 2>&1 | quiet | tail -n 8
  touch "$STEPS/$name.done"
}

echo "==== Utrecht local run $(date '+%F %T') limit=${LIMIT:-none}"

# --- setup -------------------------------------------------------------------
uv sync --group detect-extra 2>&1 | tail -n 1
if [ ! -f models/yolo11x-seg.pt ]; then
  echo "== downloading yolo11x-seg.pt"
  curl -fL -o models/yolo11x-seg.pt \
    https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11x-seg.pt
fi
if [ ! -f models/sam3.pt ]; then
  echo "models/sam3.pt is missing. Request access at https://huggingface.co/facebook/sam3," >&2
  echo "then download sam3.pt into models/ (e.g. 'uv run hf download facebook/sam3 sam3.pt --local-dir models')." >&2
  exit 1
fi
if [ -z "${TORCH_DEVICE:-}" ]; then
  TORCH_DEVICE=$(uv run python -c "import torch; print('mps' if torch.backends.mps.is_available() else 'cuda' if torch.cuda.is_available() else 'cpu')" 2>/dev/null | tail -n 1)
fi
export TORCH_DEVICE
echo "torch device: $TORCH_DEVICE"

# One SQLite writer at a time: wait for other pipeline jobs to finish.
busy='bench-finder publish|bench_finder\.(detect_aimed|vantage|recut|recentre|hero_fade|label_views|local_occlusion|triangulate|wide_views|close_wide|sweep|import_)'
while pgrep -f "$busy" | grep -v "^$$\$" >/dev/null; do
  echo "waiting for another pipeline job: $(pgrep -fl "$busy" | head -n 1)"; sleep 60
done

if [ ! -f "$STEPS/backup.done" ] && [ -f "$DATABASE_PATH" ]; then
  mkdir -p ~/bench_finder_backups
  sqlite3 "$DATABASE_PATH" ".backup '$HOME/bench_finder_backups/benches_$(date +%F)_pre_utrecht.db'"  # WAL-safe
  echo "== backup: ~/bench_finder_backups/benches_$(date +%F)_pre_utrecht.db"
  touch "$STEPS/backup.done"
fi

# --- candidates ------------------------------------------------------------------
step migrate      uv run python -m bench_finder.migrate
step import_osm   uv run python -m bench_finder.import_osm ${LIMIT:+--limit "$LIMIT"}

# --- photos and detection ------------------------------------------------------------
# Only Utrecht's search: Amsterdam has pending candidates of its own (BGT).
SEARCH_ID=$(uv run python -c "import sqlite3; print(sqlite3.connect('$DATABASE_PATH').execute(\"SELECT min(id) FROM searches WHERE query='utrecht'\").fetchone()[0])" | tail -n 1)
echo "Utrecht search id: $SEARCH_ID"
step fetch_images uv run bench-finder fetch-images --search-id "$SEARCH_ID"
step yolo         uv run python -m bench_finder.detect_aimed --bbox utrecht
step sam3         uv run --group detect-extra python -m bench_finder.detect_aimed --bbox utrecht --model sam3
step sam3_verify  uv run --group detect-extra python -m bench_finder.detect_aimed --bbox utrecht --verify-only

# --- positions and facings (geometry only) --------------------------------------------
step triangulate  uv run python -m bench_finder.triangulate apply
step water_fetch  uv run python -m bench_finder.water_facing fetch
step water_apply  uv run python -m bench_finder.water_facing apply
step water_unfaced uv run python -m bench_finder.water_facing unfaced

# --- second capture from better panoramas (Google/Apple), then detect those ----------
step vantage      uv run python -m bench_finder.vantage run
step yolo2        uv run python -m bench_finder.detect_aimed --bbox utrecht
step sam3_2       uv run --group detect-extra python -m bench_finder.detect_aimed --bbox utrecht --model sam3
step sam3_verify2 uv run --group detect-extra python -m bench_finder.detect_aimed --bbox utrecht --verify-only

# --- far round: benches still without a photo, panoramas up to 80 m ------------------
# Park and canal-bank benches are often 30-80 m from the nearest street panorama
# (all 5 photo-less benches of the 15-bench trial). A draft publish tells
# vantage --photoless which benches those are.
step draft_publish uv run bench-finder publish --bbox utrecht --include-unclassified --out "$OUT"
step vantage_far  uv run python -m bench_finder.vantage run --photoless --far 80
step yolo3        uv run python -m bench_finder.detect_aimed --bbox utrecht
step sam3_3       uv run --group detect-extra python -m bench_finder.detect_aimed --bbox utrecht --model sam3
step sam3_verify3 uv run --group detect-extra python -m bench_finder.detect_aimed --bbox utrecht --verify-only

# --- heroes ----------------------------------------------------------------------
step recentre     uv run python -m bench_finder.recentre run
step recut        uv run python -m bench_finder.recut --heroes --bbox utrecht --include-unclassified
if command -v ollama >/dev/null && ollama list 2>/dev/null | grep -q "qwen3.5:9b"; then
  step occlusion  uv run python -m bench_finder.local_occlusion
else
  echo "== occlusion: skipped (needs Ollama with qwen3.5:9b: 'ollama pull qwen3.5:9b')"
fi
step hero_masks   uv run --group detect-extra python -m bench_finder.hero_fade masks
# (hero_fade fade is not run: the site shows heroes unfaded)

# --- names and exclusions -----------------------------------------------------------
step addresses    uv run python -m bench_finder.addresses fetch
step stops        uv run python -m bench_finder.publish.exclude fetch
step platforms    uv run python -m bench_finder.publish.exclude fetch-platforms
step mark_stops   uv run python -m bench_finder.publish.exclude mark-stops

# --- free labels (models trained on Amsterdam's Flash-Lite labels) ---------------------
# "looks at" from photos + OSM (71% agree with Flash-Lite; only confident answers kept),
# bench type from photos with OSM's backrest tag deciding; off-street benches named
# after the park or square they are in. See bench_finder/free_labels.py.
[ -f data/free_models/type.json ] ||
  step free_train env BENCH_CITY=amsterdam uv run python -m bench_finder.free_labels train
step osm_context  uv run python -m bench_finder.osm_context fetch
step places       uv run python -m bench_finder.addresses places
step embed        uv run --group detect-extra python -m bench_finder.embed run --bbox utrecht
step free_labels  uv run python -m bench_finder.free_labels apply

# --- publish locally (never uploads) -------------------------------------------------
rm -f "$STEPS/publish.done"  # always rebuild the site data from the current db
step publish      uv run bench-finder publish --bbox utrecht --include-unclassified --out "$OUT"

uv run python - <<'EOF'
import json
m = json.load(open("dist-data-utrecht/manifest.json"))
print("published:", m.get("counts"))
EOF
echo "==== done $(date '+%F %T'). Utrecht site data: $OUT/"
