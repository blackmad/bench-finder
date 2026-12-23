import json
import sqlite3

import pytest
from PIL import Image

from bench_finder import sweep
from bench_finder.bakeoff import gate


def test_usable_skips_photos_with_unsure_boxes():
    b = [0, 0, 10, 10]
    assert gate.usable([(0.9, b), (0.1, b)]) == [b]
    assert gate.usable([(0.05, b)]) == []
    assert gate.usable([(0.9, b), (0.3, b)]) is None


def test_yolo_label_is_normalised_and_clipped():
    assert gate.yolo_label([[-10, 50, 50, 100]], 100, 200) == (
        "13 0.250000 0.375000 0.500000 0.250000"
    )


def test_gate_scores_need_a_box_on_the_bench():
    truth = {"a": [[0, 0, 10, 10]], "b": [[0, 0, 10, 10]], "c": []}
    dets = {
        "a": [(0.5, [0, 0, 10, 10])],
        "b": [(0.5, [50, 50, 60, 60])],  # flagged, but not the bench
        "c": [(0.03, [0, 0, 5, 5])],
    }
    low, high = gate.gate_scores(dets, truth, (0.02, 0.1))
    assert (low["found"], low["bench_views"], low["recall"]) == (1, 2, 0.5)
    assert low["flagged"] == 1.0
    assert high["flagged"] == pytest.approx(2 / 3)


def test_export_leaves_out_opted_out_sites_gold_and_the_test_area(tmp_path):
    w, s, e, n = sweep.AREAS[gate.TEST_AREA]
    db = tmp_path / "b.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE images (id, filepath, kind, bench_candidate_id);"
        "CREATE TABLE bench_candidates (id, lat, lng, source);"
        "CREATE TABLE bench_candidate_sources (bench_candidate_id, source);"
        "CREATE TABLE detections (id, image_id, model_id);"
        "CREATE TABLE detection_items (detection_id, confidence, bbox);"
        "CREATE TABLE image_annotations (image_id, annotator);"
    )
    benches = [
        (1, 52.0, 4.0, "OSM"),
        (2, 52.0, 4.0, "DE_BUURT"),
        (3, 52.0, 4.0, "OSM"),  # also listed on de-buurt.nl
        (4, (s + n) / 2, (w + e) / 2, "OSM"),  # in the test area
        (5, 52.0, 4.0, "OSM"),  # gold photo
    ]
    box = json.dumps({"x1": 10, "y1": 10, "x2": 50, "y2": 50})
    for b in benches:
        conn.execute("INSERT INTO bench_candidates VALUES (?, ?, ?, ?)", b)
        Image.new("RGB", (100, 100)).save(tmp_path / f"{b[0]}.jpg")
        conn.execute(
            "INSERT INTO images VALUES (?, ?, 'aimed', ?)", (b[0], f"{b[0]}.jpg", b[0])
        )
        conn.execute("INSERT INTO detections VALUES (?, ?, 'sam3')", (b[0], b[0]))
        conn.execute("INSERT INTO detection_items VALUES (?, 0.9, ?)", (b[0], box))
    conn.execute("INSERT INTO bench_candidate_sources VALUES (3, 'DE_BUURT')")
    conn.execute("INSERT INTO image_annotations VALUES (5, 'oracle:x')")
    conn.commit()
    conn.close()
    pytest.importorskip("ultralytics")
    out = tmp_path / "out"
    (out / "dataset/labels/train").mkdir(parents=True)
    (out / "dataset/labels/train/stale.txt").touch()
    (out / "dets_kvv_sam3.jsonl").write_text("")
    counts = gate.export(out, str(db), tmp_path, "kvv", limit=100)
    assert sum(counts.values()) == 1
    assert [p.name for p in (out / "dataset/labels").rglob("*.txt")] == ["aimed_1.txt"]
    assert "13: bench" in (out / "dataset/data.yaml").read_text()


def test_detect_refuses_to_mix_gates(tmp_path, monkeypatch):
    pytest.importorskip("ultralytics")
    monkeypatch.setattr(sweep, "area_dir", lambda area: tmp_path)
    (tmp_path / "panos.json").write_text("[]")
    (tmp_path / "yolo.jsonl").write_text(json.dumps({"pano": "p", "dets": []}) + "\n")
    with pytest.raises(SystemExit, match="yolo11x-seg"):
        sweep.detect("dacosta")


def test_confirm_refuses_results_of_another_sam_model(tmp_path, monkeypatch):
    monkeypatch.setattr(sweep, "area_dir", lambda area: tmp_path)
    (tmp_path / "panos.json").write_text("[]")
    (tmp_path / "yolo.jsonl").write_text("")
    (tmp_path / "sam3.jsonl").write_text(
        json.dumps({"pano": "p", "heading": 0, "boxes": []}) + "\n"
    )
    with pytest.raises(SystemExit, match="made with sam3:"):
        sweep.confirm("dacosta")
