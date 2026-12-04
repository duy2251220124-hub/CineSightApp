import argparse
import hashlib
import os
import shutil
import sys
import time

import torch
import ultralytics
from ultralytics import YOLO

BASE = r"c:\CineSightApp\ai_service"
DS_YAML = os.path.join(BASE, "dataset_head_v3_balanced1c.yaml")
DS_ROOT = os.path.join(BASE, "datasets", "head_v3_balanced1c")
BASE_WEIGHTS = os.path.join(BASE, "yolov8n.pt")
PROJECT_DIR = os.path.join(BASE, "runs", "detect")


def main():
    parser = argparse.ArgumentParser(description="Huấn luyện YOLOv8n 1 lớp head cân bằng & chuẩn hóa miền IR")
    parser.add_argument("--epochs", type=int, default=26)
    parser.add_argument("--batch", type=int, default=4)
    parser.add_argument("--imgsz", type=int, default=800)
    parser.add_argument("--freeze", type=int, default=4)
    parser.add_argument("--name", type=str, default="head_v11_balanced1c")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--benchmark", action="store_true", help="Chạy đúng 1 epoch đo tốc độ giây/epoch trên CPU")
    args = parser.parse_args()

    manifest_path = os.path.join(DS_ROOT, "manifest.csv")
    m_sha = "N/A"
    if os.path.isfile(manifest_path):
        with open(manifest_path, "rb") as f:
            m_sha = hashlib.sha256(f.read()).hexdigest()

    print("=" * 72, flush=True)
    print(f"CineSight YOLOv8n Clean-Balanced Training | run={args.name}", flush=True)
    print(f"Versions: ultralytics={ultralytics.__version__} | torch={torch.__version__} | python={sys.version.split()[0]}", flush=True)
    print(f"Device: cpu ({os.cpu_count()} threads) | Base: yolov8n.pt (1-class head) | Manifest SHA256: {m_sha}", flush=True)
    print("=" * 72, flush=True)

    train_kwargs = dict(
        data=DS_YAML,
        imgsz=args.imgsz,
        batch=args.batch,
        workers=2,
        cache="ram",
        device="cpu",
        project=PROJECT_DIR,
        exist_ok=True,
        seed=42,
        freeze=args.freeze,          # [Mục 2 & 7]: Giữ bộ lọc cạnh tầng thấp pretrained, chống quên thảm khốc
        optimizer="AdamW",
        lr0=0.0018,
        lrf=0.04,
        cos_lr=True,
        warmup_epochs=2.0,
        weight_decay=0.0006,         # [Mục 8]: Regularization L2
        dropout=0.10,                # [Mục 8]: Dropout đầu phân lớp
        patience=10,                 # [Mục 8]: Early Stopping trên tập val
        box=8.5,                     # [Mục 11]: Tăng trọng số CIoU định vị vật thể nhỏ (đầu người xa)
        cls=0.6,
        dfl=1.8,                     # [Mục 11]: Tăng trọng số DFL siết biên khung đầu
        hsv_h=0.0,                   # [Mục 6]: Tắt biến đổi sắc độ cầu vồng giả trên ảnh hồng ngoại đơn sắc
        hsv_s=0.0,                   # [Mục 6]: Tắt biến đổi độ bão hòa màu giả
        hsv_v=0.45,                  # [Mục 2]: Biến thiên độ sáng hồng ngoại thực tế
        degrees=2.0,                 # [Mục 2]: Nghiêng nhẹ bảo toàn phương ngang hàng ghế camera cố định
        translate=0.10,
        scale=0.30,
        fliplr=0.5,                  # [Mục 2 & 12]: Đối xứng trái - phải hoàn hảo
        mosaic=0.30,                 # [Mục 2 & 9]: Mosaic vừa phải giữ kích thước đầu người rõ nét
        close_mosaic=6,
        erasing=0.15,                # [Mục 8]: Random Erasing mô phỏng che khuất lưng ghế
        verbose=True,
    )

    if args.benchmark:
        t0 = time.time()
        model = YOLO(BASE_WEIGHTS)
        model.train(**train_kwargs, epochs=1, name="bench_1ep_v11", plots=False)
        dt = time.time() - t0
        print(f"BENCHMARK_V11_RESULT: 1 epoch took {dt:.1f}s ({dt/60:.2f} min/epoch)", flush=True)
        return

    run_dir = os.path.join(PROJECT_DIR, args.name)
    last_pt = os.path.join(run_dir, "weights", "last.pt")
    t0 = time.time()
    if args.resume and os.path.isfile(last_pt):
        print(f"Resuming from {last_pt}", flush=True)
        model = YOLO(last_pt)
        model.train(resume=True)
    else:
        model = YOLO(BASE_WEIGHTS)
        model.train(**train_kwargs, epochs=args.epochs, name=args.name, plots=True)

    dt = time.time() - t0
    print(f"TOTAL_TRAIN_SECONDS: {dt:.1f}s ({dt/60:.2f} mins)", flush=True)

    best_pt = os.path.join(run_dir, "weights", "best.pt")
    cand_out = os.path.join(BASE, "models", "head_v11_balanced_candidate.pt")
    if os.path.isfile(best_pt):
        shutil.copy2(best_pt, cand_out)
        print(f"Saved candidate model (NOT deployed to main.py without approval): {cand_out}", flush=True)
        val_m = YOLO(cand_out).val(data=DS_YAML, imgsz=args.imgsz, device="cpu", split="val")
        p = float(val_m.box.mp)
        r = float(val_m.box.mr)
        f1 = (2 * p * r / (p + r)) if (p + r) > 0 else 0.0
        print(
            f"VAL_BOX_METRICS: P={p:.4f} | R={r:.4f} | F1={f1:.4f} | "
            f"mAP@50={float(val_m.box.map50):.4f} | mAP@50-95={float(val_m.box.map):.4f}",
            flush=True,
        )


if __name__ == "__main__":
    main()
