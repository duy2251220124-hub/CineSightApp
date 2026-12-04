import argparse
import copy
import gc
import glob
import os
import random
import sys
import time

import cv2
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset
from ultralytics import YOLO

BASE = r"c:\CineSightApp\ai_service"
sys.path.insert(0, BASE)

from bag_verifier import HeadVsBagNetV3, HeadVsBagVerifier, extract_structural_context_tensor
from ir_pipeline import preprocess_ir_frame
from seat_mapper import load_seats_config

DS_ORIG_2C = os.path.join(BASE, "datasets", "head_v2")
DS_CLEAN = os.path.join(BASE, "datasets", "head_v3_balanced1c")
OUT_WEIGHTS = os.path.join(BASE, "models", "head_vs_bag_verifier_v3_candidate.pt")


class AsymmetricFocalLoss(nn.Module):
    def __init__(self, gamma_pos: float = 1.0, gamma_neg: float = 2.0, alpha_pos: float = 0.58, smoothing: float = 0.05):
        super().__init__()
        self.gamma_pos = gamma_pos
        self.gamma_neg = gamma_neg
        self.alpha_pos = alpha_pos
        self.smoothing = smoothing

    def forward(self, logits: torch.Tensor, targets: torch.Tensor, sample_weights: torch.Tensor = None) -> torch.Tensor:
        y_smooth = targets * (1.0 - self.smoothing) + 0.5 * self.smoothing
        probs = torch.sigmoid(logits)
        bce = nn.functional.binary_cross_entropy_with_logits(logits, y_smooth, reduction="none")
        p_t = targets * probs + (1.0 - targets) * (1.0 - probs)
        gamma = targets * self.gamma_pos + (1.0 - targets) * self.gamma_neg
        alpha = targets * self.alpha_pos + (1.0 - targets) * (1.0 - self.alpha_pos)
        loss = alpha * torch.pow(torch.clamp(1.0 - p_t, min=1e-6), gamma) * bce
        if sample_weights is not None:
            loss = loss * sample_weights
        return loss.mean()


def yolo_to_xyxy(cx, cy, bw, bh, w, h):
    return ((cx - bw / 2.0) * w, (cy - bh / 2.0) * h, (cx + bw / 2.0) * w, (cy + bh / 2.0) * h)


def box_iou(a, b):
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    aa = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    ba = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / (aa + ba - inter)


def jitter_box(box, rng: random.Random, scale_j=0.10):
    x1, y1, x2, y2 = box
    bw, bh = max(4.0, x2 - x1), max(4.0, y2 - y1)
    dx = rng.uniform(-scale_j, scale_j) * bw
    dy = rng.uniform(-scale_j, scale_j) * bh
    sw = rng.uniform(1.0 - scale_j, 1.0 + scale_j)
    sh = rng.uniform(1.0 - scale_j, 1.0 + scale_j)
    cx, cy = (x1 + x2) / 2.0 + dx, (y1 + y2) / 2.0 + dy
    return (cx - bw * sw / 2.0, cy - bh * sh / 2.0, cx + bw * sw / 2.0, cy + bh * sh / 2.0)


def augment_gray_patch(gray: np.ndarray, box: tuple, rng: random.Random, brighten_hoodie: bool = False) -> np.ndarray:
    x1, y1, x2, y2 = box
    h, w = gray.shape[:2]
    bw, bh = max(4.0, x2 - x1), max(4.0, y2 - y1)
    # Crop local region first before float power transform so we NEVER copy full 1920x1080 float arrays!
    rx1 = max(0, int(x1 - 0.8 * bw))
    rx2 = min(w, int(x2 + 0.8 * bw))
    ry1 = max(0, int(y1 - 0.6 * bh))
    ry2 = min(h, int(y2 + 1.4 * bh))
    sub = gray[ry1:ry2, rx1:rx2].astype(np.float32)
    gamma = rng.uniform(0.65, 1.45)
    sub = 255.0 * np.power(np.clip(sub / 255.0, 0.0, 1.0), gamma)
    if brighten_hoodie:
        sh1 = max(0, int(y1 + 0.15 * bh) - ry1)
        sh2 = min(sub.shape[0], int(y2 + 1.15 * bh) - ry1)
        sw1 = max(0, int(x1 - 0.35 * bw) - rx1)
        sw2 = min(sub.shape[1], int(x2 + 0.35 * bw) - rx1)
        sub[sh1:sh2, sw1:sw2] = np.clip(sub[sh1:sh2, sw1:sw2] * rng.uniform(1.3, 1.9) + 35.0, 0.0, 255.0)
    # Extract tensor in sub-image coordinates, then inject true perspective prior y/H!
    t = extract_structural_context_tensor(sub.astype(np.uint8), x1 - rx1, y1 - ry1, x2 - rx1, y2 - ry1)
    t[3, :, :] = float(np.clip(((y1 + y2) * 0.5) / max(1.0, float(h)), 0.0, 1.0))
    if rng.random() < 0.5:
        t = np.ascontiguousarray(t[:, :, ::-1])
    return t


def read_gt_for_image(bn: str, split: str, w: int, h: int):
    stem = os.path.splitext(bn)[0]
    heads, bags = [], []
    lp_clean = os.path.join(DS_CLEAN, "labels", split, stem + ".txt")
    if os.path.isfile(lp_clean):
        with open(lp_clean, "r", encoding="utf-8") as f:
            for ln in f:
                p = ln.strip().split()
                if len(p) == 5 and p[0] == "0":
                    heads.append(yolo_to_xyxy(*map(float, p[1:]), w, h))
    lp_2c = os.path.join(DS_ORIG_2C, "labels", split, stem + ".txt")
    if os.path.isfile(lp_2c):
        with open(lp_2c, "r", encoding="utf-8") as f:
            for ln in f:
                p = ln.strip().split()
                if len(p) == 5 and p[0] == "1":
                    bags.append(yolo_to_xyxy(*map(float, p[1:]), w, h))
    return heads, bags


def stream_build_datasets(yolo_model, seed=42):
    """Stream từng ảnh một (< 250MB RAM, không bao giờ tràn RAM swap trên laptop 8GB!)."""
    rng = random.Random(seed)
    seats_r1 = load_seats_config("room1")
    seats_r3 = load_seats_config("room3")

    X_tr, y_tr, w_tr = [], [], []
    train_paths = [ip for ip in sorted(glob.glob(os.path.join(DS_CLEAN, "images", "train", "*.*"))) if "_symglare" not in os.path.basename(ip)]
    cam_idx = 0
    for ip in train_paths:
        bn = os.path.basename(ip)
        if bn.startswith("room1_cam_edited"):
            cam_idx += 1
            if cam_idx % 4 != 1:
                continue
        im = cv2.imread(ip)
        if im is None:
            continue
        h, w = im.shape[:2]
        gray = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
        heads, bags = read_gt_for_image(bn, "train", w, h)

        for box in heads:
            x1, y1, x2, y2 = [int(round(v)) for v in box]
            patch = gray[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
            mean_br = float(patch.mean()) if patch.size > 0 else 80.0
            is_bright = mean_br >= 105.0
            X_tr.append(extract_structural_context_tensor(gray, *box))
            y_tr.append(1.0)
            w_tr.append(2.0 if is_bright else 1.0)
            if is_bright or rng.random() < 0.35:
                jb = jitter_box(box, rng, 0.12)
                X_tr.append(augment_gray_patch(gray, jb, rng, brighten_hoodie=True))
                y_tr.append(1.0)
                w_tr.append(1.8)

        for box in bags:
            X_tr.append(extract_structural_context_tensor(gray, *box))
            y_tr.append(0.0)
            w_tr.append(2.2)
            for _ in range(10):
                jb = jitter_box(box, rng, 0.14)
                X_tr.append(augment_gray_patch(gray, jb, rng, brighten_hoodie=False))
                y_tr.append(0.0)
                w_tr.append(1.8)

        clean_bgr = preprocess_ir_frame(im)[0]
        res = yolo_model.predict(clean_bgr, conf=0.14, iou=0.45, imgsz=800, classes=[0], verbose=False)
        for b in res[0].boxes:
            pbox = tuple(float(v) for v in b.xyxy[0].tolist())
            if max((box_iou(pbox, hb) for hb in heads), default=0.0) < 0.12:
                X_tr.append(extract_structural_context_tensor(gray, *pbox))
                y_tr.append(0.0)
                w_tr.append(2.2)
                jb = jitter_box(pbox, rng, 0.10)
                X_tr.append(augment_gray_patch(gray, jb, rng, brighten_hoodie=False))
                y_tr.append(0.0)
                w_tr.append(1.6)

        scfg = seats_r3 if bn.startswith("room3") else seats_r1
        if scfg:
            sx, sy = w / 1920.0, h / 1080.0
            snames = list(scfg.keys())
            rng.shuffle(snames)
            picked = 0
            for sname in snames:
                if picked >= 4:
                    break
                pts = np.array(scfg[sname], dtype=np.float32)
                sbox = (float(pts[:, 0].min()) * sx, float(pts[:, 1].min()) * sy, float(pts[:, 0].max()) * sx, float(pts[:, 1].max()) * sy)
                if all(box_iou(sbox, hb) < 0.05 for hb in heads):
                    X_tr.append(extract_structural_context_tensor(gray, *sbox))
                    y_tr.append(0.0)
                    w_tr.append(1.0)
                    picked += 1
        del im, gray, clean_bgr

    X_val, y_val, val_meta = [], [], []
    for ip in sorted(glob.glob(os.path.join(DS_CLEAN, "images", "val", "*.*"))):
        bn = os.path.basename(ip)
        im = cv2.imread(ip)
        if im is None:
            continue
        h, w = im.shape[:2]
        gray = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
        heads, bags = read_gt_for_image(bn, "val", w, h)
        for box in heads:
            t = extract_structural_context_tensor(gray, *box)
            X_val.append(t)
            y_val.append(1.0)
            x1, y1, x2, y2 = [int(round(v)) for v in box]
            patch = gray[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
            val_meta.append((bn, float(patch.mean()) if patch.size > 0 else 80.0, t))
        for box in bags:
            X_val.append(extract_structural_context_tensor(gray, *box))
            y_val.append(0.0)
        clean_bgr = preprocess_ir_frame(im)[0]
        res = yolo_model.predict(clean_bgr, conf=0.15, iou=0.45, imgsz=800, classes=[0], verbose=False)
        for b in res[0].boxes:
            pbox = tuple(float(v) for v in b.xyxy[0].tolist())
            if max((box_iou(pbox, hb) for hb in heads), default=0.0) < 0.12:
                X_val.append(extract_structural_context_tensor(gray, *pbox))
                y_val.append(0.0)
        del im, gray, clean_bgr

    n_pos = sum(1 for v in y_tr if v > 0.5)
    print(f"Verifier V3 streamed datasets: train={len(X_tr)} (pos={n_pos}, neg={len(X_tr)-n_pos}) | val_crops={len(X_val)}", flush=True)
    return (
        torch.tensor(np.stack(X_tr, axis=0), dtype=torch.float32),
        torch.tensor(y_tr, dtype=torch.float32),
        torch.tensor(w_tr, dtype=torch.float32),
        torch.tensor(np.stack(X_val, axis=0), dtype=torch.float32),
        torch.tensor(y_val, dtype=torch.float32),
        val_meta,
    )


@torch.no_grad()
def eval_val_f1(net: nn.Module, X_val: torch.Tensor, y_val: torch.Tensor, thr: float = 0.35):
    net.eval()
    probs = torch.sigmoid(net(X_val)).cpu().numpy()
    yt = y_val.cpu().numpy()
    pred = (probs >= thr).astype(np.float32)
    tp = float(((pred == 1) & (yt == 1)).sum())
    fp = float(((pred == 1) & (yt == 0)).sum())
    fn = float(((pred == 0) & (yt == 1)).sum())
    tn = float(((pred == 0) & (yt == 0)).sum())
    p = tp / max(1.0, tp + fp)
    r = tp / max(1.0, tp + fn)
    f1 = (2 * p * r / (p + r)) if (p + r) > 0 else 0.0
    neg_rej = tn / max(1.0, tn + fp)
    return p, r, f1, neg_rej


def main():
    t0 = time.time()
    torch.set_num_threads(4)
    parser = argparse.ArgumentParser()
    parser.add_argument("--yolo", type=str, default=os.path.join(BASE, "models", "head_v11_balanced_candidate.pt"))
    parser.add_argument("--epochs", type=int, default=22)
    args = parser.parse_args()

    torch.manual_seed(42)
    np.random.seed(42)
    yolo_path = args.yolo if os.path.isfile(args.yolo) else os.path.join(BASE, "models", "best_head_v2.pt")
    print(f"Streaming crop extraction with YOLO: {yolo_path}", flush=True)
    yolo_model = YOLO(yolo_path)
    X_tr, y_tr, w_tr, X_val, y_val, val_meta = stream_build_datasets(yolo_model)
    del yolo_model
    gc.collect()
    print(f"Crop extraction finished in {time.time()-t0:.1f}s. Starting CNN training...", flush=True)

    loader = DataLoader(TensorDataset(X_tr, y_tr, w_tr), batch_size=64, shuffle=True)
    net = HeadVsBagNetV3()
    criterion = AsymmetricFocalLoss(gamma_pos=1.0, gamma_neg=2.0, alpha_pos=0.58, smoothing=0.05)
    opt = torch.optim.AdamW(net.parameters(), lr=1.5e-3, weight_decay=2e-3)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs, eta_min=5e-5)

    best_score = -1.0
    best_state = None
    best_ep = 0
    no_improve = 0

    for ep in range(1, args.epochs + 1):
        net.train()
        tot_loss = 0.0
        for xb, yb, wb in loader:
            opt.zero_grad()
            logits = net(xb)
            loss = criterion(logits, yb, wb)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 2.0)
            opt.step()
            tot_loss += float(loss.item()) * len(xb)
        sched.step()

        vp, vr, vf1, vrej = eval_val_f1(net, X_val, y_val, thr=0.35)
        comp = 0.75 * vf1 + 0.25 * vrej
        if comp > best_score + 1e-4:
            best_score = comp
            best_state = copy.deepcopy(net.state_dict())
            best_ep = ep
            no_improve = 0
        else:
            no_improve += 1

        if ep in (1, 5, 10, 15, 22) or no_improve == 0:
            print(f"  Ep {ep:02d}/{args.epochs} ({time.time()-t0:.1f}s) | loss={tot_loss/len(X_tr):.4f} | Val P={vp:.4f} R={vr:.4f} F1={vf1:.4f} NegRej={vrej:.4f} {'*BEST*' if ep==best_ep else ''}", flush=True)
        if no_improve >= 7:
            print(f"  [Early Stopping] Triggered at epoch {ep} (best epoch={best_ep})", flush=True)
            break

    torch.save(best_state, OUT_WEIGHTS)
    net.load_state_dict(best_state)
    net.eval()

    with torch.no_grad():
        head_tensors = torch.from_numpy(np.stack([m[2] for m in val_meta], axis=0))
        probs = torch.sigmoid(net(head_tensors)).cpu().numpy()
    kept = sum(1 for pr in probs if pr >= 0.30)
    dropped = [(m[0], round(float(pr), 3), round(m[1], 1)) for m, pr in zip(val_meta, probs) if pr < 0.30]
    print(f"Saved HeadVsBagNetV3 (epoch {best_ep}) in {time.time()-t0:.1f}s -> Val GT Heads kept={kept}/{len(val_meta)} ({100*kept/max(1,len(val_meta)):.2f}%) | dropped={dropped}", flush=True)


if __name__ == "__main__":
    main()
