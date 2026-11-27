"""Does a local vision-language model beat our free models? Same tests, same benches.

Any OpenAI-compatible server works (llama-server, Ollama). Three tests, all on
Amsterdam, each against the reference the free models were measured on:

  looks     "looks at" + bench type for a fixed random sample of benches with
            confirmed photos (up to 3 per bench, one request), vs Flash-Lite's
            fused labels. SigLIP probes: looks at 71%, type 86% (5-fold CV).
  (Ollama models are asked with thinking off: qwen3-vl:8b otherwise reasons for
  minutes per gallery without answering. llama-server models may think, 8k tokens.)
  hero      the owner's lead-photo picks: the model sees the bench's gallery and
            names the best photo. SigLIP scorer 116/267, ranking ~40%, Haiku 53%.

Answers are cached per item (data/vlm_eval/<tag>_<test>.jsonl), so a run resumes.

    llama-server -m Inkling-2-Mini-UD-Q4_K_XL.gguf --mmproj mmproj-F16.gguf --port 8080 &
    uv run python -m bench_finder.vlm_eval run --url http://127.0.0.1:8080/v1 --tag inkling2mini
    uv run python -m bench_finder.vlm_eval run --url http://127.0.0.1:11434/v1 \\
        --model qwen3-vl:8b --tag qwen3vl8b
    uv run python -m bench_finder.vlm_eval score
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import random
import re
import time
from pathlib import Path

import requests


OUT = Path("data/vlm_eval")
SAMPLE = 300
SEED = 11
LONG_SIDE = 768
CATEGORIES = [
    "water",
    "park",
    "playground",
    "square",
    "residential_street",
    "busy_street",
    "courtyard",
    "other",
]
TYPES = ["backrest", "backless", "picnic", "other"]

LOOKS_PROMPT = f"""These street-level photos show the same public bench in Amsterdam.
Answer two questions about that bench.
1. What does a person sitting on the bench look out at? One of: {", ".join(CATEGORIES)}.
   (residential_street = a quiet street; busy_street = a main road with traffic.)
2. What kind of bench is it? One of: {", ".join(TYPES)}.
   (backrest = has a back to lean on; backless = a plain seat or slab; picnic = a picnic table.)
Reply with JSON only: {{"looks_at": "...", "bench_type": "..."}}"""

HERO_PROMPT = """These {n} street-level photos (numbered 1 to {n}, in order) were taken
near one public bench. Which photo would make the best lead photo for that bench on
a map: the bench clearly visible, not hidden or tiny, a pleasant view of it?
Reply with JSON only: {{"best": <photo number>}}"""


def _img_b64(path: Path) -> str:
    from PIL import Image

    im = Image.open(path).convert("RGB")
    im.thumbnail((LONG_SIDE, LONG_SIDE))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode()


def ask(
    url: str, model: str, prompt: str, images: list[Path], max_tokens: int = 8192
) -> str:
    if url.rstrip("/").endswith(
        ":11434/v1"
    ):  # Ollama: native API can turn thinking off
        r = requests.post(
            url.rstrip("/").removesuffix("/v1") + "/api/chat",
            json={
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": prompt,
                        "images": [_img_b64(p) for p in images],
                    }
                ],
                "think": False,
                "stream": False,
                "options": {"temperature": 0, "num_predict": 512},
            },
            timeout=600,
        )
        r.raise_for_status()
        return r.json()["message"].get("content") or ""
    content = [
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{_img_b64(p)}"},
        }
        for p in images
    ] + [{"type": "text", "text": prompt}]
    r = requests.post(
        f"{url}/chat/completions",
        json={
            "model": model,
            "messages": [{"role": "user", "content": content}],
            "temperature": 0,
            "max_tokens": max_tokens,
        },
        timeout=600,
    )
    r.raise_for_status()
    choice = r.json()["choices"][0]
    msg = choice["message"]
    # Thinking models: the answer is in content; if the budget ran out first,
    # the reasoning is all there is (finish_reason "length").
    text = (
        msg.get("content") or msg.get("reasoning_content") or msg.get("reasoning") or ""
    )
    return text if choice.get("finish_reason") != "length" else f"{text}\n[cut off]"


def _json(text: str) -> dict:
    m = re.findall(r"\{[^{}]*\}", text)
    for chunk in reversed(m):  # the answer comes after any reasoning
        try:
            return json.loads(chunk)
        except json.JSONDecodeError:
            continue
    return {}


def looks_items() -> list[dict]:
    """A fixed random sample of Flash-Lite-labelled benches with confirmed photos."""
    from bench_finder.embed import gated_images
    from bench_finder.looks_at_eval import reference
    from bench_finder.publish.images import render_source

    looks = reference("data/benches.db", "looks_at")
    types = reference("data/benches.db", "type")
    photos: dict[int, list[Path]] = {}
    for _, bid, fp in gated_images("data/benches.db", None):
        p = render_source(Path("images") / Path(fp).name, faded=False)
        if bid in looks and p.is_file():
            photos.setdefault(bid, []).append(p)
    ids = sorted(b for b in photos if b in types)
    random.Random(SEED).shuffle(ids)
    return [
        {
            "key": b,
            "photos": [str(p) for p in photos[b][:3]],
            "looks_at": looks[b][2],
            "bench_type": types[b][2],
        }
        for b in ids[:SAMPLE]
    ]


def hero_items() -> list[dict]:
    from bench_finder.hero_eval import galleries

    return [
        {
            "key": g["bench"],
            "photos": g["paths"],
            "want": g["ids"].index(g["want"]),
        }
        for g in galleries(6)
        if all(p and Path(p).is_file() for p in g["paths"])
    ]


def run(url: str, model: str, tag: str, tests: list[str]) -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    stats = {}
    for test in tests:
        items = looks_items() if test == "looks" else hero_items()
        path = OUT / f"{tag}_{test}.jsonl"
        done = (
            {json.loads(line)["key"] for line in path.read_text().splitlines()}
            if path.exists()
            else set()
        )
        t0, n = time.time(), 0
        for it in items:
            if it["key"] in done:
                continue
            photos = [Path(p) for p in it["photos"]]
            prompt = (
                LOOKS_PROMPT if test == "looks" else HERO_PROMPT.format(n=len(photos))
            )
            try:
                text = ask(url, model, prompt, photos)
            except requests.RequestException as e:
                text = f"ERROR {e}"
            with path.open("a") as f:
                f.write(
                    json.dumps({**it, "answer": _json(text), "raw": text[-400:]}) + "\n"
                )
            n += 1
            if n % 25 == 0:
                print(f"{test}: {n} in {time.time() - t0:.0f}s", flush=True)
        stats[test] = {
            "asked": n,
            "seconds": round(time.time() - t0),
            "items": len(items),
        }
    return stats


def score() -> dict:
    out: dict = {}
    for path in sorted(OUT.glob("*.jsonl")):
        tag, test = path.stem.rsplit("_", 1)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        res = out.setdefault(tag, {})
        if test == "looks":
            la = [r["answer"].get("looks_at") == r["looks_at"] for r in rows]
            bt = [r["answer"].get("bench_type") == r["bench_type"] for r in rows]
            res["looks_at"] = (
                f"{sum(la)}/{len(rows)} = {sum(la) / max(len(rows), 1):.0%}"
            )
            res["bench_type"] = (
                f"{sum(bt)}/{len(rows)} = {sum(bt) / max(len(rows), 1):.0%}"
            )
            res["unparsed"] = sum(not r["answer"] for r in rows)
        else:
            hit = [r["answer"].get("best") == r["want"] + 1 for r in rows]
            chance = sum(1 / len(r["photos"]) for r in rows)
            res["hero"] = f"{sum(hit)}/{len(rows)} = {sum(hit) / max(len(rows), 1):.0%}"
            res["hero_chance"] = round(chance)
    out["reference"] = {
        "looks_at": "SigLIP+OSM 71%, SigLIP 71% (5-fold CV, all benches)",
        "bench_type": "SigLIP 86% (always 'backrest' 81%)",
        "hero": "SigLIP scorer 116/267 = 43%, Haiku 130/247 = 53%, ranking ~40%",
    }
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("cmd", choices=["run", "score"])
    ap.add_argument("--url", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--model", default="local")
    ap.add_argument("--tag", default="model")
    ap.add_argument("--tests", default="looks,hero")
    a = ap.parse_args()
    if a.cmd == "run":
        print(run(a.url, a.model, a.tag, a.tests.split(",")))
    else:
        print(json.dumps(score(), indent=1))


if __name__ == "__main__":
    main()
