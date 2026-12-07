"""Build a candidate dataset from verified source labels while keeping sessions together."""

import argparse
import csv
import hashlib
import json
import shutil
import unicodedata
from pathlib import Path

import cv2
import numpy as np


AI_DIR = Path(__file__).resolve().parents[1]
SOURCE = AI_DIR / "datasets" / "head_v2_clean1c"
DESTINATION = AI_DIR / "datasets" / "head_session_v12"
PARTITIONS = {
    ("cam_edited", "suat1_phim_chieu"): "train",
    ("cam_edited", "suat1_den_sang_ra_ve"): "train",
    ("room3_scenario_pack", "room3_scenarios"): "val",
    ("cam_edited", "suat2_phim_chieu"): "test",
}
BALANCED_PARTITIONS = {
    **PARTITIONS,
    ("room3_scenario_pack", "room3_scenarios"): "train",
    ("room1_scenario_pack", "room1_scenarios"): "val",
}
NEAR_DUPLICATE_MAE = 0.8


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _thumbnail(path):
    gray = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise ValueError(f"Unreadable image {path.name}")
    return cv2.resize(gray, (96, 54), interpolation=cv2.INTER_AREA).astype(np.int16)


def load_rows(partitions):
    rows = []
    with (SOURCE / "manifest.csv").open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader)
        for row in reader:
            name, camera, _, _, session, previous_split, checked = row
            split = partitions.get((camera, session))
            if split is None or checked.casefold() != "có":
                continue
            image = SOURCE / "images" / previous_split / name
            label = SOURCE / "labels" / previous_split / f"{image.stem}.txt"
            labels = label.read_text(encoding="utf-8-sig").splitlines()
            if any(line.split()[0] != "0" for line in labels if line.strip()):
                raise ValueError(f"Expected one head class in {label.name}")
            thumb = _thumbnail(image)
            rows.append((row, split, image, label, file_digest(image), thumb))
    return header, rows


def load_regression_refs(image_root):
    manifest = AI_DIR.parent / "scratch" / "verify_step0" / "manifest.json"
    frames = json.loads(manifest.read_text(encoding="utf-8-sig"))["frames"]
    refs = []
    for entry in frames:
        group, name = entry["image"].split("/", 1)
        images = [
            file for file in (image_root / group).iterdir()
            if file.is_file() and unicodedata.normalize("NFC", file.name) == name
        ]
        if len(images) != 1:
            raise ValueError(f"Expected exactly one regression image for {entry['image']}")
        refs.append((entry["image"], file_digest(images[0]), _thumbnail(images[0])))
    return refs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--balanced", action="store_true", help="Include verified dense room 3 scenarios in training.")
    parser.add_argument("--regression-root", type=Path, help="Root of original R images used only for overlap checks.")
    args = parser.parse_args()
    if args.balanced and not args.regression_root:
        parser.error("--balanced requires --regression-root to exclude R from training and validation.")

    partitions = BALANCED_PARTITIONS if args.balanced else PARTITIONS
    destination = AI_DIR / "datasets" / "head_session_v13" if args.balanced else DESTINATION
    header, rows = load_rows(partitions)
    rejected_regression = []
    if args.balanced:
        refs = load_regression_refs(args.regression_root)
        filtered = []
        for entry in rows:
            row, split, _, _, digest, thumb = entry
            overlap = next(
                (key for key, reference_digest, reference_thumb in refs
                 if digest == reference_digest or np.abs(thumb-reference_thumb).mean() <= NEAR_DUPLICATE_MAE),
                None,
            )
            if overlap:
                rejected_regression.append({"image": row[0], "split": split, "similar_to": overlap})
            else:
                filtered.append(entry)
        rows = filtered
    reserved = [entry for entry in rows if entry[1] != "train"]
    kept = []
    skipped = []
    for entry in rows:
        row, split, _, _, digest, thumb = entry
        overlap = next(
            (other for other in reserved if other[1] != split and
             (digest == other[4] or np.abs(thumb - other[5]).mean() <= NEAR_DUPLICATE_MAE)),
            None,
        )
        if overlap and split != "train":
            raise ValueError(f"Validation/test overlap: {row[0]} and {overlap[0][0]}")
        if overlap:
            skipped.append({"image": row[0], "similar_to": overlap[0][0]})
        else:
            kept.append(entry)

    counts = {}
    for split in ("train", "val", "test"):
        subset = [entry for entry in kept if entry[1] == split]
        counts[split] = {
            "images": len(subset),
            "heads": sum(
                sum(bool(line.strip()) for line in e[3].read_text(encoding="utf-8-sig").splitlines())
                for e in subset
            ),
        }
        if not subset:
            raise ValueError(f"Empty split {split}")

    destination.mkdir(parents=True, exist_ok=False)
    for split in counts:
        for folder in ("images", "labels"):
            (destination / folder / split).mkdir(parents=True)
    manifest = destination / "manifest.csv"
    with manifest.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for row, split, image, label, _, _ in kept:
            shutil.copyfile(image, destination / "images" / split / image.name)
            shutil.copyfile(label, destination / "labels" / split / label.name)
            writer.writerow([*row[:5], split, row[6]])
    (destination / "data.yaml").write_text(
        f"path: {destination.as_posix()}\n"
        "train: images/train\nval: images/val\ntest: images/test\nnames:\n  0: head\n",
        encoding="utf-8",
    )
    audit = {
        "partitions": {" / ".join(key): value for key, value in partitions.items()},
        "counts": counts,
        "rejected_train_matches": skipped,
        "rejected_regression_matches": rejected_regression,
        "near_duplicate_mean_gray_error": NEAR_DUPLICATE_MAE,
        "manifest_sha256": file_digest(manifest),
    }
    (destination / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(audit, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
