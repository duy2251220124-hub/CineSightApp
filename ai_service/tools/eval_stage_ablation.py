"""Run the CineSight IR stages offline against a manifest of still images."""

import argparse
import hashlib
import json
import statistics
import sys
import time
import unicodedata
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import torch
from ultralytics import YOLO

AI_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AI_DIR))

from bag_verifier import HeadVsBagVerifier
from ir_pipeline import predict_heads_ir, preprocess_ir_frame
from seat_mapper import load_seats_config, normalize_seat, process_ai_detections

BASE_CONFIG = {
    "conf": 0.20, "iou": 0.45, "imgsz": 800, "flip_wbf": True, "far_zoom": True,
    "verifier_thresh": 0.215, "verifier_bypass": 0.71,
}
LABEL_SOURCES = ("HUMAN_VERIFIED", "SAVED_AI_DIFF")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def file_sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load_image(path):
    data = path.read_bytes()
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"Unreadable image: {path.name}")
    return image, hashlib.sha256(data).hexdigest()


def source_image(root, key):
    folder, name = key.split("/", 1)
    if folder in (".", "..") or Path(folder).name != folder or Path(name).name != name:
        raise ValueError(f"Expected a group and filename: {key}")
    matches = [
        item for item in (root / folder).iterdir()
        if item.is_file() and unicodedata.normalize("NFC", item.name) == name
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected one source match for {key}, found {len(matches)}")
    return matches[0]


class DetectorCalls:
    """Record raw results or present them to the real IR pipeline without YOLO."""

    def __init__(self, *, detector=None, recorded=None):
        self.detector = detector
        self.recorded = recorded
        self.calls = []
        self.elapsed_ms = 0.0

    def predict(self, images, **options):
        shapes = [list(image.shape) for image in images] if isinstance(images, list) else [list(images.shape)]
        request = {"shapes": shapes, "options": options}
        if self.detector is not None:
            started = time.perf_counter()
            results = self.detector.predict(images, device="cpu", **options)
            self.elapsed_ms += (time.perf_counter() - started) * 1000
            boxes = [
                [box.xyxy[0].tolist() + [float(box.conf[0])] for box in result.boxes]
                for result in results
            ]
            self.calls.append({"request": request, "boxes": boxes})
            return results

        index = len(self.calls)
        if index >= len(self.recorded) or self.recorded[index]["request"] != request:
            raise ValueError("Detector call changed. Rebuild the baseline before replaying this cache.")
        cached = self.recorded[index]
        self.calls.append(cached)
        return [
            SimpleNamespace(boxes=[
                SimpleNamespace(xyxy=np.array([box[:4]]), conf=np.array([box[4]]))
                for box in image_boxes
            ])
            for image_boxes in cached["boxes"]
        ]


class RecordedVerifier(HeadVsBagVerifier):
    def __init__(self, path, config):
        super().__init__(str(path), config["verifier_thresh"], config["verifier_bypass"])
        if self.model is None:
            raise ValueError(f"Cannot load verifier: {path.name}")
        self.reset()

    def reset(self):
        self.calls = []
        self.region = "far_tile"
        self.elapsed_ms = 0.0

    def filter_head_boxes(self, img, head_boxes, prob_thresh=None):
        self.region = "full_frame"
        try:
            return super().filter_head_boxes(img, head_boxes, prob_thresh)
        finally:
            self.region = "far_tile"

    def score_boxes(self, img, head_boxes, *, neutral_position=False):
        started = time.perf_counter()
        scores = super().score_boxes(img, head_boxes, neutral_position=neutral_position)
        self.elapsed_ms += (time.perf_counter() - started) * 1000
        self.calls.append({"region": self.region, "boxes": head_boxes, "scores": scores,
                           "neutral_position": neutral_position})
        return scores


def mapper_inputs(boxes, img):
    h, w = img.shape[:2]
    sx, sy = 1920.0 / w, 1080.0 / h
    return [
        ((x1 + x2) / 2 * sx, (y1 + 0.78 * (y2 - y1)) * sy, conf,
         (x2 - x1) * sx, (y2 - y1) * sy)
        for x1, y1, x2, y2, conf in boxes
    ]


def evaluate_image(entry, path, config, seats, *, detector, verifier, prior, stage):
    raw, digest = load_image(path)
    if entry.get("source_sha256") not in (None, digest):
        raise ValueError(f"Image changed after the manifest was prepared: {entry['image']}")
    if prior is not None and prior["image_sha256"] != digest:
        raise ValueError(f"Image changed after caching: {entry['image']}")

    started = time.perf_counter()
    img, brightness, sharpness, clahe = preprocess_ir_frame(raw)
    preprocess_ms = (time.perf_counter() - started) * 1000

    started = time.perf_counter()
    if stage == "mapper":
        stage1 = prior["stage1"]
        stage2 = prior["stage2"]
        boxes = stage2["kept_boxes"]
        yolo_ms = verifier_ms = inference_ms = None
    else:
        calls = DetectorCalls(
            detector=detector, recorded=prior["stage1"] if stage == "verifier" else None
        )
        verifier.reset()
        boxes = predict_heads_ir(
            calls, img, conf=config["conf"], iou=config["iou"], imgsz=config["imgsz"],
            use_flip_wbf=config["flip_wbf"], already_preprocessed=True,
            verifier=verifier, use_far_zoom=config["far_zoom"], seats_config=seats,
        )
        stage1 = calls.calls
        if stage == "verifier" and len(stage1) != len(prior["stage1"]):
            raise ValueError(f"Detector calls were left unused: {entry['image']}")
        stage2 = {"score_calls": verifier.calls, "kept_boxes": boxes}
        yolo_ms = None if stage == "verifier" else calls.elapsed_ms
        verifier_ms = verifier.elapsed_ms
        inference_ms = (time.perf_counter() - started) * 1000

    anchors = mapper_inputs(boxes, img)
    started = time.perf_counter()
    found, seat_boxes = process_ai_detections(anchors, seats, img=img, return_details=True)
    mapper_ms = (time.perf_counter() - started) * 1000
    reference = {normalize_seat(seat) for seat in entry["reference_seats"]}
    ignored = {normalize_seat(seat) for seat in entry.get("ignore_seats", [])}
    missing = sorted((reference - found) - ignored)
    extra = sorted((found - reference) - ignored)
    v_occ = {normalize_seat(seat) for seat in entry.get("verified_occupied_seats", [])}
    v_emp = {normalize_seat(seat) for seat in entry.get("verified_empty_seats", [])}
    spot_fn = sorted((v_occ - found) - ignored)
    spot_fp = sorted((found & v_emp) - ignored)
    human = entry["label_source"] == "HUMAN_VERIFIED"
    effective_delta = (len(found - ignored) - len(reference - ignored)) if human else (len(found) - len(reference))
    timings = {
        "preprocess": preprocess_ms, "yolo": yolo_ms,
        "verifier_score": verifier_ms, "stages1_2": inference_ms, "mapper": mapper_ms,
        "end_to_end": preprocess_ms + inference_ms + mapper_ms
        if stage in ("baseline", "detector") else None,
    }
    return {
        **entry, "image_sha256": digest, "width": raw.shape[1], "height": raw.shape[0],
        "preprocess": {"brightness": brightness, "sharpness": sharpness, "clahe": clahe},
        "stage1": stage1,
        "stage2": stage2,
        "stage3": {"inputs": anchors, "seats": sorted(found), "seat_boxes_1920": seat_boxes},
        "comparison": {
            **({"fn": missing, "fp": extra} if human else {"removed_vs_saved": missing, "added_vs_saved": extra}),
            "spot_fn": spot_fn,
            "spot_fp": spot_fp,
            "ignored_seats": sorted(ignored),
            "signed_count_delta": effective_delta,
            "exact_seats": not missing and not extra,
        },
        "timing_ms": {key: round(val, 3) if val is not None else None for key, val in timings.items()},
    }


def summarize(rows, source):
    group = [row for row in rows if row["label_source"] == source]
    if not group:
        return {"images": 0}
    scores = [row["comparison"] for row in group]
    deltas = [s["signed_count_delta"] for s in scores]
    metrics = ("fn", "fp") if source == "HUMAN_VERIFIED" else ("removed_vs_saved", "added_vs_saved")
    mean_timing = {}
    for key in group[0]["timing_ms"]:
        values = [row["timing_ms"][key] for row in group if row["timing_ms"][key] is not None]
        mean_timing[key] = round(statistics.mean(values), 3) if values else None
    return {
        "images": len(group),
        "heads_after_verifier": sum(len(row["stage2"]["kept_boxes"]) for row in group),
        **{key: sum(len(s[key]) for s in scores) for key in metrics},
        "spot_fn": sum(len(s.get("spot_fn", [])) for s in scores),
        "spot_fp": sum(len(s.get("spot_fp", [])) for s in scores),
        "signed_count_delta_total": sum(deltas),
        "mean_abs_count_delta": round(statistics.mean(map(abs, deltas)), 3),
        "max_abs_count_delta": max(map(abs, deltas)),
        "exact_images": sum(s["exact_seats"] for s in scores),
        "mean_timing_ms": mean_timing,
    }


def check_trace(rows, trace, config, hashes):
    if config != trace["config"] or hashes["detector"] != trace["model_sha256"] or hashes["verifier"] != trace["verifier_sha256"]:
        raise ValueError("Baseline configuration or weights do not match the recorded trace.")
    group = {row["image"]: row for row in rows}
    results = []
    for old in trace["cases"]:
        key = f"Tinh huong rap 1-2-4/{old['name']}"
        new = group.get(key)
        if new is None:
            raise ValueError(f"Trace frame is missing from the manifest: {key}")
        new_seats, new_boxes = new["stage3"]["seats"], np.asarray(new["stage2"]["kept_boxes"])
        old_boxes = np.asarray(old["all_head_boxes"])
        original, flipped = new["stage1"][0]["boxes"]
        boxes_match = new_boxes.shape == old_boxes.shape and bool(np.allclose(new_boxes, old_boxes, rtol=0, atol=1e-4))
        match = {
            "image": key, "seats_match": new_seats == sorted(old["predicted"]),
            "heads_match": boxes_match,
            "raw_counts_match": len(original) == old["counts"]["orig_boxes"] and len(flipped) == old["counts"]["flip_boxes"],
        }
        results.append(match)
        if not all(match[name] for name in ("seats_match", "heads_match", "raw_counts_match")):
            raise ValueError(f"Baseline drift: {match}")
    return results


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="JSON cache/report path")
    parser.add_argument("--stage", choices=("baseline", "mapper", "verifier", "detector"), default="baseline")
    parser.add_argument("--cache", type=Path, help="Baseline JSON cache for an isolated replay")
    parser.add_argument("--expected-trace", type=Path, help="Baseline trace to assert for a baseline run")
    parser.add_argument("--detector-weights", type=Path)
    parser.add_argument("--verifier-weights", type=Path)
    parser.add_argument("--verifier-threshold", type=float)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    if args.out.suffix.lower() != ".json" or args.threads < 1:
        parser.error("Provide a JSON output path and a positive CPU thread count.")
    if (args.stage == "baseline") == bool(args.cache):
        parser.error("Provide --cache for a single-stage replay only.")
    if args.cache and args.cache.resolve() == args.out.resolve():
        parser.error("Write the replay to a separate report path.")
    if args.expected_trace and args.stage != "baseline":
        parser.error("--expected-trace is for baseline runs.")
    if args.detector_weights and args.stage != "detector":
        parser.error("--detector-weights requires --stage detector.")
    if (args.verifier_weights or args.verifier_threshold is not None) and args.stage != "verifier":
        parser.error("Verifier overrides require --stage verifier.")
    if args.verifier_threshold is not None and not 0 <= args.verifier_threshold <= 1:
        parser.error("Verifier threshold must be between 0 and 1.")
    return args


def main():
    args = arguments()
    torch.set_num_threads(args.threads)
    cv2.setNumThreads(min(2, args.threads))
    manifest = read_json(args.manifest)
    entries = manifest["frames"]
    if not entries or len({row["image"] for row in entries}) != len(entries):
        raise ValueError("Manifest must contain unique, non-empty frame entries.")
    prior = read_json(args.cache) if args.cache else None
    if prior is not None and prior["stage"] != "baseline":
        raise ValueError("The cache must come from a baseline run.")
    old_rows = {row["image"]: row for row in prior["frames"]} if prior else {}
    config = dict(prior["config"] if prior else BASE_CONFIG)
    if args.verifier_threshold is not None:
        config["verifier_thresh"] = args.verifier_threshold
    detector_path = args.detector_weights or AI_DIR / "models" / "best_head_v2.pt"
    verifier_path = args.verifier_weights or AI_DIR / "models" / "head_vs_bag_verifier_v3.pt"
    rooms = sorted({entry["room_id"] for entry in entries})
    seat_fingerprints = {
        room: file_sha256(AI_DIR / "seats_configs" / f"seats_config_{room}.json")
        for room in rooms if room in {"room1", "room2", "room3", "room4"}
    }
    if len(seat_fingerprints) != len(rooms):
        raise ValueError("Unknown room ID in manifest.")
    fingerprints = {
        "detector": file_sha256(detector_path), "verifier": file_sha256(verifier_path),
        "detector_code": file_sha256(AI_DIR / "ir_pipeline.py"),
        "verifier_code": file_sha256(AI_DIR / "bag_verifier.py"),
        "mapper_code": file_sha256(AI_DIR / "seat_mapper.py"),
    }
    if prior:
        mutable = {args.stage, f"{args.stage}_code"}
        for key, digest in fingerprints.items():
            if key not in mutable and digest != prior["fingerprints"][key]:
                raise ValueError(f"A frozen stage changed: {key}")
        if any(prior["seat_fingerprints"].get(room) != digest for room, digest in seat_fingerprints.items()):
            raise ValueError("Seat calibration changed since the baseline.")
    configs = {room: load_seats_config(room) for room in rooms}
    detector = YOLO(detector_path) if args.stage in ("baseline", "detector") else None
    if detector is not None and len(detector.names) != 1:
        raise ValueError("This evaluator expects the single-class IR pipeline.")
    verifier = RecordedVerifier(verifier_path, config) if args.stage != "mapper" else None
    rows = []
    for entry in entries:
        key, room = entry["image"], entry["room_id"]
        if entry["label_source"] not in LABEL_SOURCES:
            raise ValueError(f"Unsupported label source: {entry['label_source']}")
        row = evaluate_image(
            entry, source_image(args.source_root, key), config, configs[room],
            detector=detector, verifier=verifier, prior=old_rows[key] if prior else None, stage=args.stage,
        )
        rows.append(row)
        print(f"{len(rows)}/{len(entries)} {key} | {len(row['stage3']['seats'])} ghế", flush=True)

    trace_checks = check_trace(rows, read_json(args.expected_trace), config, fingerprints) if args.expected_trace else []
    result = {
        "version": 1, "stage": args.stage, "hardware": "CPU", "threads": args.threads,
        "config": config, "fingerprints": fingerprints, "seat_fingerprints": seat_fingerprints,
        "baseline_trace_checks": trace_checks,
        "summary": {source: summarize(rows, source) for source in LABEL_SOURCES},
        "frames": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"frames": len(rows), "trace_checks": len(trace_checks), **result["summary"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
