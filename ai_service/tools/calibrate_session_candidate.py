"""Select detector thresholds on the session-split validation set."""

import argparse
import json
import statistics
import sys
from pathlib import Path

import cv2
import numpy as np
import torch
from ultralytics import YOLO


AI_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AI_DIR))
from ir_pipeline import preprocess_ir_frame


def read_samples(dataset, split):
    samples = []
    for path in sorted((dataset / "images" / split).glob("*.jpg")):
        frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        height, width = frame.shape[:2]
        label = dataset / "labels" / split / f"{path.stem}.txt"
        boxes = []
        for line in label.read_text(encoding="utf-8-sig").splitlines():
            if not line.strip():
                continue
            _, x, y, w, h = map(float, line.split())
            boxes.append(((x-w/2)*width, (y-h/2)*height, (x+w/2)*width, (y+h/2)*height))
        samples.append((preprocess_ir_frame(frame)[0], np.array(boxes).reshape(-1, 4)))
    if not samples:
        raise ValueError(f"No images found in {split}")
    return samples


def match_heads(predictions, expected):
    remaining = expected.copy()
    matched = 0
    for box in predictions:
        if not len(remaining):
            break
        size = np.maximum(np.minimum(remaining[:, 2:], box[2:]) - np.maximum(remaining[:, :2], box[:2]), 0)
        intersect = np.prod(size, axis=1)
        union = np.prod(box[2:] - box[:2]) + np.prod(remaining[:, 2:] - remaining[:, :2], axis=1) - intersect
        overlap = intersect / np.maximum(union, 1e-9)
        best = int(np.argmax(overlap))
        if overlap[best] >= 0.5:
            matched += 1
            remaining = np.delete(remaining, best, axis=0)
    return matched


def evaluate(model, samples, iou, confidences, imgsz):
    matches = {conf: [] for conf in confidences}
    for start in range(0, len(samples), 4):
        batch = samples[start:start + 4]
        results = model.predict(
            [frame for frame, _ in batch], conf=min(confidences), iou=iou,
            imgsz=imgsz, device="cpu", classes=[0], verbose=False,
        )
        for result, (_, expected) in zip(results, batch):
            boxes = result.boxes.xyxy.cpu().numpy()
            scores = result.boxes.conf.cpu().numpy()
            for confidence in confidences:
                selected = boxes[scores >= confidence]
                tp = match_heads(selected, expected)
                matches[confidence].append((tp, len(expected) - tp, len(selected) - tp))

    for confidence, counts in matches.items():
        tp, fn, fp = map(sum, zip(*counts))
        signed = [extra - missing for _, missing, extra in counts]
        yield {
            "conf": confidence, "iou": iou, "imgsz": imgsz,
            "tp": tp, "fn": fn, "fp": fp, "f1": 2 * tp / max(1, 2 * tp + fn + fp),
            "count_mae": statistics.mean(map(abs, signed)),
            "count_median_abs": statistics.median(map(abs, signed)),
            "count_max_abs": max(map(abs, signed)),
            "count_bias": statistics.mean(signed),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, default=AI_DIR / "datasets/head_session_v12")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--conf-values", type=float, nargs="+", default=[0.16, 0.20, 0.24])
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose a new calibration output file.")
    if any(not 0 < value <= 1 for value in args.conf_values):
        parser.error("Confidence thresholds must be above zero and at most one.")
    torch.set_num_threads(3)
    cv2.setNumThreads(1)
    images = read_samples(args.dataset, "val")
    model = YOLO(args.weights)
    results = []
    for iou in (0.40, 0.45, 0.50):
        results.extend(evaluate(model, images, iou, sorted(set(args.conf_values)), args.imgsz))
    best = max(results, key=lambda row: (row["f1"], -row["count_mae"]))
    report = {
        "split": "val", "images": len(images), "heads": sum(len(boxes) for _, boxes in images),
        "weights": args.weights.name, "best": best, "threshold_grid": results,
    }
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "threshold_grid"}, indent=2))


if __name__ == "__main__":
    main()
