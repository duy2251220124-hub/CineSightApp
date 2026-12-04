import argparse
import glob
import hashlib
import os
import sys
import time

import cv2
import numpy as np
import torch
import ultralytics
from ultralytics import YOLO

BASE = r"c:\CineSightApp\ai_service"
sys.path.insert(0, BASE)
from bag_verifier import HeadVsBagVerifier

DS_YAML = os.path.join(BASE, "dataset_head_v2_clean1c.yaml")
DS_ROOT = os.path.join(BASE, "datasets", "head_v2_clean1c")
BASE_WEIGHTS = os.path.join(BASE, "yolov8n.pt")
PROJECT_DIR = os.path.join(BASE, "runs", "detect")


def eval_counting_on_val(weights_path: str, conf_list=(0.20, 0.22, 0.24, 0.28), verifier_path=None, prob_thresh=0.22, bypass=0.75):
    model = YOLO(weights_path)
    verifier = HeadVsBagVerifier(weights_path=verifier_path, prob_thresh=prob_thresh, high_conf_bypass=bypass) if verifier_path else None
    val_imgs = sorted(glob.glob(os.path.join(DS_ROOT, "images", "val", "*.*")))
    gt_counts = []
    loaded = []
    for ip in val_imgs:
        stem = os.path.splitext(os.path.basename(ip))[0]
        lp = os.path.join(DS_ROOT, "labels", "val", stem + ".txt")
        gt = 0
        if os.path.isfile(lp):
            with open(lp, "r", encoding="utf-8") as f:
                gt = sum(1 for ln in f if ln.strip() and ln.split()[0] == "0")
        gt_counts.append(gt)
        loaded.append((ip, cv2.imread(ip), gt))

    print(f"\n=== VAL COUNTING EVALUATION ({len(loaded)} images, {sum(gt_counts)} GT heads) ===")
    for conf in conf_list:
        abs_raw, sig_raw = [], []
        abs_ver, sig_ver = [], []
        for _, im, gt in loaded:
            res = model.predict(im, conf=conf, iou=0.45, imgsz=800, classes=[0], verbose=False)
            boxes = [
                (float(b.xyxy[0][0]), float(b.xyxy[0][1]), float(b.xyxy[0][2]), float(b.xyxy[0][3]), float(b.conf[0]))
                for r in res
                for b in r.boxes
            ]
            d_raw = len(boxes) - gt
            abs_raw.append(abs(d_raw))
            sig_raw.append(d_raw)
            if verifier:
                kept = verifier.filter_head_boxes(im, boxes)
                d_v = len(kept) - gt
                abs_ver.append(abs(d_v))
                sig_ver.append(d_v)
        ar, sr = np.array(abs_raw), np.array(sig_raw)
        print(f"  conf={conf:.2f} [YOLO only] MAE={ar.mean():.2f} Med={np.median(ar):.1f} Max={ar.max()} Bias={sr.mean():+.2f} Zero={(ar==0).sum()}/{len(ar)}")
        if verifier:
            av, sv = np.array(abs_ver), np.array(sig_ver)
            print(f"  conf={conf:.2f} [+Verifier] MAE={av.mean():.2f} Med={np.median(av):.1f} Max={av.max()} Bias={sv.mean():+.2f} Zero={(av==0).sum()}/{len(av)}")


def main():
    parser = argparse.ArgumentParser(description="Huấn luyện lại YOLOv8n 1 lớp head sạch (từ yolov8n.pt gốc)")
    parser.add_argument("--epochs", type=int, default=25)
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--imgsz", type=int, default=800)
    parser.add_argument("--name", type=str, default="head_v10_clean1c")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--benchmark", action="store_true", help="Chạy đúng 1 epoch đo tốc độ thật giây/epoch trên CPU")
    args = parser.parse_args()

    manifest_path = os.path.join(DS_ROOT, "manifest.csv")
    m_sha = "N/A"
    if os.path.isfile(manifest_path):
        with open(manifest_path, "rb") as f:
            m_sha = hashlib.sha256(f.read()).hexdigest()

    print("=" * 70)
    print(f"CineSight YOLOv8n 1-Class Training | run={args.name}")
    print(f"Versions: ultralytics={ultralytics.__version__} | torch={torch.__version__} | python={sys.version.split()[0]}")
    print(f"Device: cpu ({os.cpu_count()} cores) | Manifest SHA256: {m_sha}")
    print("=" * 70)

    if args.benchmark:
        t0 = time.time()
        model = YOLO(BASE_WEIGHTS)
        model.train(
            data=DS_YAML,
            epochs=1,
            imgsz=args.imgsz,
            batch=args.batch,
            workers=2,
            cache="ram",
            device="cpu",
            project=PROJECT_DIR,
            name="bench_1ep_clean1c",
            exist_ok=True,
            plots=False,
            verbose=True,
        )
        dt = time.time() - t0
        print(f"BENCHMARK_RESULT: 1 epoch took {dt:.1f}s ({dt/60:.2f} min/epoch)")
        return

    run_dir = os.path.join(PROJECT_DIR, args.name)
    last_pt = os.path.join(run_dir, "weights", "last.pt")
    if args.resume and os.path.isfile(last_pt):
        print(f"Resuming from {last_pt}")
        model = YOLO(last_pt)
        model.train(resume=True)
    else:
        model = YOLO(BASE_WEIGHTS)
        t0 = time.time()
        model.train(
            data=DS_YAML,
            epochs=args.epochs,
            imgsz=args.imgsz,
            batch=args.batch,
            workers=2,
            cache="ram",
            device="cpu",
            project=PROJECT_DIR,
            name=args.name,
            exist_ok=True,
            seed=42,
            optimizer="AdamW",
            lr0=0.002,
            lrf=0.05,
            cos_lr=True,
            patience=10,
            hsv_v=0.45,
            degrees=8.0,
            translate=0.12,
            scale=0.35,
            fliplr=0.5,
            mosaic=0.8,
            close_mosaic=6,
            erasing=0.15,
            plots=True,
            verbose=True,
        )
        print(f"TOTAL_TRAIN_SECONDS: {time.time()-t0:.1f}s")

    best_pt = os.path.join(run_dir, "weights", "best.pt")
    cand_out = os.path.join(BASE, "models", f"{args.name}_candidate.pt")
    if os.path.isfile(best_pt):
        import shutil
        shutil.copy2(best_pt, cand_out)
        print(f"Saved candidate model (NOT deployed to main.py yet): {cand_out}")
        val_m = YOLO(cand_out).val(data=DS_YAML, imgsz=args.imgsz, device="cpu", split="val")
        print(
            f"VAL_METRICS: mAP@50={float(val_m.box.map50):.4f} | mAP@50-95={float(val_m.box.map):.4f} "
            f"| P={float(val_m.box.mp):.4f} | R={float(val_m.box.mr):.4f}"
        )
        v_cur = os.path.join(BASE, "models", "head_vs_bag_verifier.pt")
        eval_counting_on_val(
            cand_out,
            verifier_path=v_cur if os.path.isfile(v_cur) else None,
            prob_thresh=0.28,
            bypass=0.76,
        )


if __name__ == "__main__":
    main()
