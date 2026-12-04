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

from bag_verifier import HeadVsBagNet, HeadVsBagVerifier, extract_context_tensor
from seat_mapper import load_seats_config

DS_2CLASS = os.path.join(BASE, "datasets", "head_v2")
OUT_WEIGHTS = os.path.join(BASE, "models", "head_vs_bag_verifier_v2_candidate.pt")


def yolo_to_xyxy(cx, cy, bw, bh, w, h):
    x1 = (cx - bw / 2.0) * w
    y1 = (cy - bh / 2.0) * h
    x2 = (cx + bw / 2.0) * w
    y2 = (cy + bh / 2.0) * h
    return x1, y1, x2, y2


def box_iou(a, b):
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    aa = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    ba = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / (aa + ba - inter)


def load_gt_boxes(split: str, exclude_names: set = None):
    items = []
    for ip in sorted(glob.glob(os.path.join(DS_2CLASS, "images", split, "*.*"))):
        bn = os.path.basename(ip)
        if exclude_names and bn in exclude_names:
            continue
        stem = os.path.splitext(bn)[0]
        lp = os.path.join(DS_2CLASS, "labels", split, stem + ".txt")
        im = cv2.imread(ip)
        if im is None:
            continue
        h, w = im.shape[:2]
        gray = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
        heads, bags = [], []
        if os.path.isfile(lp):
            with open(lp, "r", encoding="utf-8") as f:
                for ln in f:
                    p = ln.strip().split()
                    if len(p) != 5:
                        continue
                    cid = int(p[0])
                    box = yolo_to_xyxy(float(p[1]), float(p[2]), float(p[3]), float(p[4]), w, h)
                    if cid == 0:
                        heads.append(box)
                    elif cid == 1:
                        bags.append(box)
        items.append({"path": ip, "name": bn, "bgr": im, "gray": gray, "w": w, "h": h, "heads": heads, "bags": bags})
    return items


def augment_tensor(t: np.ndarray, rng: random.Random) -> np.ndarray:
    ch0 = t[0].copy()
    ch1 = t[1].copy()
    if rng.random() < 0.5:
        ch0 = np.ascontiguousarray(ch0[:, ::-1])
        ch1 = np.ascontiguousarray(ch1[:, ::-1])
    # Brightness & contrast jitter (covers bright hoodies/white jackets & dark IR corners)
    alpha = rng.uniform(0.75, 1.30)
    beta = rng.uniform(-0.12, 0.12)
    ch0 = np.clip(ch0 * alpha + beta, 0.0, 1.0)
    return np.stack([ch0, ch1], axis=0).astype(np.float32)


def jitter_box(box, rng: random.Random, scale_j=0.10):
    x1, y1, x2, y2 = box
    bw, bh = max(4.0, x2 - x1), max(4.0, y2 - y1)
    dx = rng.uniform(-scale_j, scale_j) * bw
    dy = rng.uniform(-scale_j, scale_j) * bh
    sw = rng.uniform(1.0 - scale_j, 1.0 + scale_j)
    sh = rng.uniform(1.0 - scale_j, 1.0 + scale_j)
    cx, cy = (x1 + x2) / 2.0 + dx, (y1 + y2) / 2.0 + dy
    return (cx - bw * sw / 2.0, cy - bh * sh / 2.0, cx + bw * sw / 2.0, cy + bh * sh / 2.0)


def build_training_tensors(train_items, yolo_model, old_verifier, seed=42):
    rng = random.Random(seed)
    X_list, y_list, w_list = [], [], []
    seats_r1 = load_seats_config("room1")
    seats_r3 = load_seats_config("room3")

    hard_pos_count = 0
    fp_neg_count = 0
    bag_neg_count = 0
    empty_neg_count = 0

    for item in train_items:
        gray = item["gray"]
        heads = item["heads"]
        bags = item["bags"]

        # 1. All GT human heads (positives) + hard-positive mining (old verifier score < 0.55)
        if heads:
            old_probs = old_verifier.score_boxes(item["bgr"], [(*b, 0.5) for b in heads])
            for box, old_p in zip(heads, old_probs):
                t = extract_context_tensor(gray, *box)
                is_hard = old_p < 0.55
                X_list.append(t)
                y_list.append(1.0)
                w_list.append(2.5 if is_hard else 1.0)
                # Add augmented jittered positive for hard positives (hoodies, bright shirts, edge leans)
                if is_hard:
                    hard_pos_count += 1
                    for _ in range(3):
                        jb = jitter_box(box, rng, 0.12)
                        X_list.append(augment_tensor(extract_context_tensor(gray, *jb), rng))
                        y_list.append(1.0)
                        w_list.append(2.0)
                elif rng.random() < 0.25:
                    jb = jitter_box(box, rng, 0.08)
                    X_list.append(augment_tensor(extract_context_tensor(gray, *jb), rng))
                    y_list.append(1.0)
                    w_list.append(1.0)

        # 2. All GT bag boxes (heavily augmented negatives)
        for box in bags:
            t = extract_context_tensor(gray, *box)
            X_list.append(t)
            y_list.append(0.0)
            w_list.append(2.5)
            bag_neg_count += 1
            for _ in range(18):
                jb = jitter_box(box, rng, 0.14)
                X_list.append(augment_tensor(extract_context_tensor(gray, *jb), rng))
                y_list.append(0.0)
                w_list.append(2.0)
                bag_neg_count += 1

        # 3. Real YOLO false positives on train (conf >= 0.14, IoU < 0.12 with all GT heads)
        res = yolo_model.predict(item["bgr"], conf=0.14, iou=0.45, imgsz=800, classes=[0], verbose=False)
        for r in res:
            for b in r.boxes:
                pbox = tuple(float(v) for v in b.xyxy[0].tolist())
                max_iou = max((box_iou(pbox, hb) for hb in heads), default=0.0)
                if max_iou < 0.12:
                    X_list.append(extract_context_tensor(gray, *pbox))
                    y_list.append(0.0)
                    w_list.append(2.0)
                    fp_neg_count += 1
                    for _ in range(2):
                        jb = jitter_box(pbox, rng, 0.10)
                        X_list.append(augment_tensor(extract_context_tensor(gray, *jb), rng))
                        y_list.append(0.0)
                        w_list.append(1.5)
                        fp_neg_count += 1

        # 4. Random empty seat crops (up to 4 per image)
        scfg = seats_r3 if item["name"].startswith("room3") else seats_r1
        if scfg:
            sx, sy = item["w"] / 1920.0, item["h"] / 1080.0
            snames = list(scfg.keys())
            rng.shuffle(snames)
            picked = 0
            for sname in snames:
                if picked >= 4:
                    break
                pts = np.array(scfg[sname], dtype=np.float32)
                sbox = (
                    float(pts[:, 0].min()) * sx,
                    float(pts[:, 1].min()) * sy,
                    float(pts[:, 0].max()) * sx,
                    float(pts[:, 1].max()) * sy,
                )
                if all(box_iou(sbox, hb) < 0.05 for hb in heads):
                    X_list.append(extract_context_tensor(gray, *sbox))
                    y_list.append(0.0)
                    w_list.append(0.8)
                    empty_neg_count += 1
                    picked += 1

    print(
        f"Verifier train crops built: total={len(X_list)} | pos={sum(1 for y in y_list if y > 0.5)} (hard_pos_orig={hard_pos_count}) "
        f"| neg={sum(1 for y in y_list if y < 0.5)} (bags={bag_neg_count}, yolo_fp={fp_neg_count}, empty_seats={empty_neg_count})"
    )
    return (
        torch.tensor(np.stack(X_list, axis=0), dtype=torch.float32),
        torch.tensor(y_list, dtype=torch.float32),
        torch.tensor(w_list, dtype=torch.float32),
    )


def evaluate_verifier_on_val(val_items, yolo_model, verifier, label):
    # First cache YOLO predictions once per val image
    abs_e, sig_e = [], []
    gt_head_kept, gt_head_total = 0, 0
    gt_bag_rej, gt_bag_total = 0, 0
    for item in val_items:
        if item["heads"]:
            probs = verifier.score_boxes(item["bgr"], [(*b, 0.5) for b in item["heads"]])
            gt_head_kept += sum(1 for p in probs if p >= verifier.prob_thresh)
            gt_head_total += len(item["heads"])
        if item["bags"]:
            probs = verifier.score_boxes(item["bgr"], [(*b, 0.5) for b in item["bags"]])
            gt_bag_rej += sum(1 for p in probs if p < verifier.prob_thresh)
            gt_bag_total += len(item["bags"])
        hboxes = item["yolo_boxes"]
        kept = verifier.filter_head_boxes(item["bgr"], hboxes)
        diff = len(kept) - len(item["heads"])
        sig_e.append(diff)
        abs_e.append(abs(diff))
    arr_a, arr_s = np.array(abs_e), np.array(sig_e)
    print(
        f"  [{label}] thr={verifier.prob_thresh:.2f} bypass={verifier.high_conf_bypass:.2f} | "
        f"GT_Head_Keep={gt_head_kept}/{gt_head_total} ({100*gt_head_kept/max(1,gt_head_total):.1f}%) | "
        f"GT_Bag_Rej={gt_bag_rej}/{gt_bag_total} ({100*gt_bag_rej/max(1,gt_bag_total):.1f}%) | "
        f"ValCount MAE={arr_a.mean():.2f} Med={np.median(arr_a):.1f} Max={arr_a.max()} Bias={arr_s.mean():+.2f} Zero={(arr_a==0).sum()}/{len(arr_a)}"
    )
    return arr_a.mean(), gt_head_kept / max(1, gt_head_total)


def main():
    t0 = time.time()
    torch.manual_seed(42)
    np.random.seed(42)

    yolo_path = os.path.join(BASE, "models", "best_head_v2.pt")
    print(f"Loading YOLO ({yolo_path}) and current HeadVsBagVerifier...")
    yolo_model = YOLO(yolo_path)
    old_verifier = HeadVsBagVerifier()

    val_items = load_gt_boxes("val")
    val_names = {it["name"] for it in val_items}
    train_items = load_gt_boxes("train", exclude_names=val_names)
    print(f"Loaded clean zero-leakage train={len(train_items)} imgs, val={len(val_items)} imgs", flush=True)

    # Cache val YOLO predictions once
    for item in val_items:
        res = yolo_model.predict(item["bgr"], conf=0.24, iou=0.45, imgsz=800, classes=[0], verbose=False)
        item["yolo_boxes"] = [
            (float(b.xyxy[0][0]), float(b.xyxy[0][1]), float(b.xyxy[0][2]), float(b.xyxy[0][3]), float(b.conf[0]))
            for r in res
            for b in r.boxes
        ]

    print("\n--- BEFORE (Current HeadVsBagVerifier on VAL) ---")
    evaluate_verifier_on_val(val_items, yolo_model, old_verifier, "OLD_VERIFIER")

    X, y, sw = build_training_tensors(train_items, yolo_model, old_verifier)
    loader = DataLoader(TensorDataset(X, y, sw), batch_size=64, shuffle=True)

    net = HeadVsBagNet()
    opt = torch.optim.AdamW(net.parameters(), lr=1.5e-3, weight_decay=1e-4)
    epochs = 22
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs)
    # Asymmetric pos_weight=1.5 favors keeping genuine human heads over false-dropping
    bce = nn.BCEWithLogitsLoss(reduction="none", pos_weight=torch.tensor([1.5]))

    net.train()
    for ep in range(1, epochs + 1):
        tot_loss = 0.0
        for xb, yb, wb in loader:
            opt.zero_grad()
            logits = net(xb)
            loss = (bce(logits, yb) * wb).mean()
            loss.backward()
            opt.step()
            tot_loss += float(loss.item()) * len(xb)
        sched.step()
        if ep in (1, 5, 10, 15, 22):
            print(f"  Epoch {ep:02d}/{epochs} | loss={tot_loss/len(X):.4f}")

    net.eval()
    torch.save(net.state_dict(), OUT_WEIGHTS)
    print(f"\nSaved candidate verifier: {OUT_WEIGHTS} ({time.time()-t0:.1f}s)")

    print("\n--- AFTER (HeadVsBagVerifier v2 sweep on VAL) ---")
    for thr in (0.18, 0.22, 0.26, 0.30, 0.35):
        for byp in (0.72, 0.78, 0.84):
            cand = HeadVsBagVerifier(weights_path=OUT_WEIGHTS, prob_thresh=thr, high_conf_bypass=byp)
            evaluate_verifier_on_val(val_items, yolo_model, cand, "NEW_V2")

    # Quick diagnostic check on the user's screenshot snapshot (room2__2026-11-29T12_35_raw.jpg)
    snap = os.path.join(BASE, "uploads", "scan_snapshots", "room2__2026-11-29T12_35_raw.jpg")
    if os.path.isfile(snap):
        print("\n--- CHECK ON USER SCREENSHOT (G06 & D11) ---")
        sim = cv2.imread(snap)
        cand = HeadVsBagVerifier(weights_path=OUT_WEIGHTS, prob_thresh=0.22, high_conf_bypass=0.75)
        r = yolo_model.predict(sim, conf=0.14, iou=0.45, imgsz=800, classes=[0], verbose=False)
        boxes = [(float(b.xyxy[0][0]), float(b.xyxy[0][1]), float(b.xyxy[0][2]), float(b.xyxy[0][3]), float(b.conf[0])) for rr in r for b in rr.boxes]
        probs = cand.score_boxes(sim, boxes)
        for bx, pr in sorted(zip(boxes, probs), key=lambda t: t[1]):
            if pr < 0.70 or bx[4] < 0.25:
                print(f"  box=({bx[0]:.0f},{bx[1]:.0f},{bx[2]:.0f},{bx[3]:.0f}) yolo_conf={bx[4]:.3f} -> NEW_V2 P(head)={pr:.4f}")


if __name__ == "__main__":
    main()
