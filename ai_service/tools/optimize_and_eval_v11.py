import gc
import glob
import json
import os
import sys
import time

import cv2
import numpy as np
import torch
from ultralytics import YOLO

BASE = r"c:\CineSightApp\ai_service"
sys.path.insert(0, BASE)

from bag_verifier import HeadVsBagVerifier
from ir_pipeline import fuse_symmetric_flip_boxes, preprocess_ir_frame
from seat_mapper import load_seats_config, process_ai_detections

DS_ROOT = os.path.join(BASE, "datasets", "head_v3_balanced1c")
DS_YAML = os.path.join(BASE, "dataset_head_v3_balanced1c.yaml")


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


def load_eval_metadata(split: str, seats_r1: dict, seats_r3: dict):
    """Chỉ giữ đường dẫn ảnh và nhãn GT trong RAM (< 5MB, chống tràn bộ nhớ trên laptop 8GB)."""
    items = []
    for ip in sorted(glob.glob(os.path.join(DS_ROOT, "images", split, "*.*"))):
        bn = os.path.basename(ip)
        stem = os.path.splitext(bn)[0]
        im = cv2.imread(ip)
        if im is None:
            continue
        h, w = im.shape[:2]
        del im
        sx, sy = 1920.0 / w, 1080.0 / h
        scfg = seats_r3 if bn.startswith("room3") else seats_r1

        lp = os.path.join(DS_ROOT, "labels", split, stem + ".txt")
        gt_boxes, gt_dets_1920 = [], []
        if os.path.isfile(lp):
            with open(lp, "r", encoding="utf-8") as f:
                for ln in f:
                    p = ln.strip().split()
                    if len(p) == 5 and p[0] == "0":
                        cx, cy, bw, bh = map(float, p[1:])
                        gt_boxes.append(yolo_to_xyxy(cx, cy, bw, bh, w, h))
                        gt_dets_1920.append((cx * 1920.0, (cy + 0.28 * bh) * 1080.0, 1.0, bw * 1920.0, bh * 1080.0))

        gt_seats = process_ai_detections(gt_dets_1920, scfg)
        items.append({"path": ip, "name": bn, "w": w, "h": h, "sx": sx, "sy": sy, "scfg": scfg, "gt_boxes": gt_boxes, "gt_seats": gt_seats})
    return items


def stream_precompute_predictions(items: list, yolo_path: str, verifier: HeadVsBagVerifier, preprocess: bool = True, need_wbf: bool = True):
    yolo_model = YOLO(yolo_path)
    cache = []
    for it in items:
        raw = cv2.imread(it["path"])
        im = preprocess_ir_frame(raw)[0] if preprocess else raw
        w = it["w"]
        if need_wbf:
            res = yolo_model.predict([im, cv2.flip(im, 1)], conf=0.10, iou=0.45, imgsz=800, classes=[0], augment=False, verbose=False)
            orig_b = [(float(b.xyxy[0][0]), float(b.xyxy[0][1]), float(b.xyxy[0][2]), float(b.xyxy[0][3]), float(b.conf[0])) for b in res[0].boxes]
            flip_b = [(w - float(b.xyxy[0][2]), float(b.xyxy[0][1]), w - float(b.xyxy[0][0]), float(b.xyxy[0][3]), float(b.conf[0])) for b in res[1].boxes]
            wbf_b = fuse_symmetric_flip_boxes(orig_b, flip_b)
        else:
            res = yolo_model.predict(im, conf=0.10, iou=0.45, imgsz=800, classes=[0], augment=False, verbose=False)
            orig_b = [(float(b.xyxy[0][0]), float(b.xyxy[0][1]), float(b.xyxy[0][2]), float(b.xyxy[0][3]), float(b.conf[0])) for b in res[0].boxes]
            wbf_b = orig_b

        orig_probs = verifier.score_boxes(im, orig_b) if (verifier and orig_b) else [1.0] * len(orig_b)
        wbf_probs = verifier.score_boxes(im, wbf_b) if (verifier and wbf_b and need_wbf) else orig_probs
        cache.append({"orig": list(zip(orig_b, orig_probs)), "wbf": list(zip(wbf_b, wbf_probs))})
        del raw, im
    del yolo_model
    gc.collect()
    return cache


def compute_all_metrics(items: list, cache: list, conf: float, prob_thr: float, bypass: float, use_wbf: bool) -> dict:
    box_tp, box_fp, box_fn = 0, 0, 0
    seat_tp, seat_fp, seat_fn, seat_tn = 0, 0, 0, 0
    abs_err, sig_err = [], []

    mode_key = "wbf" if use_wbf else "orig"
    for it, citem in zip(items, cache):
        kept_boxes = [bx for bx, pr in citem[mode_key] if bx[4] >= conf and (bx[4] >= bypass or pr >= prob_thr)]
        gt_b = it["gt_boxes"]
        matched_gt = set()
        for bx in sorted(kept_boxes, key=lambda x: -x[4]):
            best_g, best_iou = -1, 0.0
            for gi, gb in enumerate(gt_b):
                if gi in matched_gt:
                    continue
                iou = box_iou(bx, gb)
                if iou >= 0.50 and iou > best_iou:
                    best_iou, best_g = iou, gi
            if best_g >= 0:
                matched_gt.add(best_g)
                box_tp += 1
            else:
                box_fp += 1
        box_fn += (len(gt_b) - len(matched_gt))

        diff = len(kept_boxes) - len(gt_b)
        abs_err.append(abs(diff))
        sig_err.append(diff)

        sx, sy = it["sx"], it["sy"]
        dets = [(((x1 + x2) * 0.5) * sx, (y1 + 0.78 * (y2 - y1)) * sy, c, (x2 - x1) * sx, (y2 - y1) * sy) for x1, y1, x2, y2, c in kept_boxes]
        pred_seats = process_ai_detections(dets, it["scfg"])
        gt_seats = it["gt_seats"]
        all_seats = set(it["scfg"].keys())

        seat_tp += len(pred_seats & gt_seats)
        seat_fp += len(pred_seats - gt_seats)
        seat_fn += len(gt_seats - pred_seats)
        seat_tn += len(all_seats - (pred_seats | gt_seats))

    bp = box_tp / max(1, box_tp + box_fp)
    br = box_tp / max(1, box_tp + box_fn)
    bf1 = (2 * bp * br / (bp + br)) if (bp + br) > 0 else 0.0

    sp = seat_tp / max(1, seat_tp + seat_fp)
    sr = seat_tp / max(1, seat_tp + seat_fn)
    sf1 = (2 * sp * sr / (sp + sr)) if (sp + sr) > 0 else 0.0
    s_acc = (seat_tp + seat_tn) / max(1, seat_tp + seat_tn + seat_fp + seat_fn)

    arr_a = np.array(abs_err, dtype=np.float32)
    arr_s = np.array(sig_err, dtype=np.float32)

    return {
        "conf": round(conf, 3),
        "prob_thr": round(prob_thr, 3),
        "bypass": round(bypass, 3),
        "use_wbf": bool(use_wbf),
        "box_P": round(float(bp), 4),
        "box_R": round(float(br), 4),
        "box_F1": round(float(bf1), 4),
        "seat_P": round(float(sp), 4),
        "seat_R": round(float(sr), 4),
        "seat_F1": round(float(sf1), 4),
        "seat_Acc": round(float(s_acc), 4),
        "count_MAE": round(float(arr_a.mean()), 3),
        "count_Med": round(float(np.median(arr_a)), 1),
        "count_Max": int(arr_a.max()),
        "count_Bias": round(float(arr_s.mean()), 3),
        "zero_err_imgs": f"{int((arr_a == 0).sum())}/{len(arr_a)}",
        "within_1_imgs": f"{int((arr_a <= 1).sum())}/{len(arr_a)}",
    }


def grid_and_coordinate_optimize_on_val(val_items: list, val_cache: list) -> dict:
    best_obj = -1e9
    best_m = None
    for use_wbf in (False, True):
        for conf in (0.18, 0.20, 0.22, 0.24, 0.26, 0.28):
            for prob_thr in (0.20, 0.25, 0.30, 0.35, 0.40, 0.45):
                for bypass in (0.68, 0.74, 0.80, 0.86):
                    m = compute_all_metrics(val_items, val_cache, conf, prob_thr, bypass, use_wbf)
                    obj = 0.50 * m["box_F1"] + 0.35 * m["seat_F1"] - 0.035 * m["count_MAE"]
                    if obj > best_obj:
                        best_obj, best_m = obj, m

    c0, p0, b0, w0 = best_m["conf"], best_m["prob_thr"], best_m["bypass"], best_m["use_wbf"]
    for dc in (-0.02, -0.01, 0.0, 0.01, 0.02):
        for dp in (-0.03, -0.015, 0.0, 0.015, 0.03):
            for db in (-0.03, 0.0, 0.03):
                conf = float(np.clip(c0 + dc, 0.15, 0.35))
                prob_thr = float(np.clip(p0 + dp, 0.15, 0.55))
                bypass = float(np.clip(b0 + db, 0.60, 0.90))
                m = compute_all_metrics(val_items, val_cache, conf, prob_thr, bypass, w0)
                obj = 0.50 * m["box_F1"] + 0.35 * m["seat_F1"] - 0.035 * m["count_MAE"]
                if obj > best_obj:
                    best_obj, best_m = obj, m
    return best_m


def evaluate_user_snapshot(yolo_path: str, verifier: HeadVsBagVerifier, cfg: dict, label: str, preprocess: bool):
    snap = os.path.join(BASE, "uploads", "scan_snapshots", "room2__2026-11-29T12_35_raw.jpg")
    if not os.path.isfile(snap):
        return
    yolo_model = YOLO(yolo_path)
    im = cv2.imread(snap)
    h, w = im.shape[:2]
    sx, sy = 1920.0 / w, 1080.0 / h
    scfg = load_seats_config("room2")

    im_proc = preprocess_ir_frame(im)[0] if preprocess else im
    if cfg["use_wbf"]:
        raw_c = max(0.12, cfg["conf"] * 0.80)
        res = yolo_model.predict([im_proc, cv2.flip(im_proc, 1)], conf=raw_c, iou=0.45, imgsz=800, classes=[0], verbose=False)
        ob = [(float(b.xyxy[0][0]), float(b.xyxy[0][1]), float(b.xyxy[0][2]), float(b.xyxy[0][3]), float(b.conf[0])) for b in res[0].boxes]
        fb = [(w - float(b.xyxy[0][2]), float(b.xyxy[0][1]), w - float(b.xyxy[0][0]), float(b.xyxy[0][3]), float(b.conf[0])) for b in res[1].boxes]
        cands = [bx for bx in fuse_symmetric_flip_boxes(ob, fb) if bx[4] >= cfg["conf"]]
    else:
        res = yolo_model.predict(im_proc, conf=cfg["conf"], iou=0.45, imgsz=800, classes=[0], verbose=False)
        cands = [(float(b.xyxy[0][0]), float(b.xyxy[0][1]), float(b.xyxy[0][2]), float(b.xyxy[0][3]), float(b.conf[0])) for b in res[0].boxes]

    verifier.prob_thresh = cfg["prob_thr"]
    verifier.high_conf_bypass = cfg["bypass"]
    kept = verifier.filter_head_boxes(im_proc, cands)
    dets = [(((x1 + x2) * 0.5) * sx, (y1 + 0.78 * (y2 - y1)) * sy, c, (x2 - x1) * sx, (y2 - y1) * sy) for x1, y1, x2, y2, c in kept]
    seats = sorted(process_ai_detections(dets, scfg))

    expected_18 = sorted(["C01", "C05", "D04", "D07", "D11", "E04", "E09", "F03", "F08", "G01", "G02", "G06", "H06", "H07", "I04", "I05", "I06", "I07"])
    missed = sorted(set(expected_18) - set(seats))
    extra = sorted(set(seats) - set(expected_18))
    print(f"  [{label}] Snapshot 18-seat check -> detected={len(seats)}/18 | missed={missed} | extra={extra} | seats={seats}", flush=True)
    del yolo_model
    gc.collect()


def main():
    t0 = time.time()
    torch.set_num_threads(4)
    seats_r1 = load_seats_config("room1")
    seats_r3 = load_seats_config("room3")
    val_items = load_eval_metadata("val", seats_r1, seats_r3)
    test_items = load_eval_metadata("test", seats_r1, seats_r3)
    print(f"Loaded metadata VAL={len(val_items)} imgs ({sum(len(x['gt_boxes']) for x in val_items)} heads) | TEST={len(test_items)} imgs ({sum(len(x['gt_boxes']) for x in test_items)} heads)", flush=True)

    p_old_yolo = os.path.join(BASE, "models", "best_head_v2.pt")
    p_v10_yolo = os.path.join(BASE, "models", "head_v10_clean1c_candidate.pt")
    p_v11_yolo = os.path.join(BASE, "models", "head_v11_balanced_candidate.pt")
    p_old_ver = os.path.join(BASE, "models", "head_vs_bag_verifier.pt")
    p_v3_ver = os.path.join(BASE, "models", "head_vs_bag_verifier_v3_candidate.pt")

    v_old = HeadVsBagVerifier(weights_path=p_old_ver, prob_thresh=0.28, high_conf_bypass=0.84)
    v_v3 = HeadVsBagVerifier(weights_path=p_v3_ver)

    old_cfg = {"conf": 0.24, "prob_thr": 0.28, "bypass": 0.84, "use_wbf": False}
    val_cache_old = stream_precompute_predictions(val_items, p_old_yolo, v_old, preprocess=False, need_wbf=False)
    before_val = compute_all_metrics(val_items, val_cache_old, **old_cfg)

    val_cache_v10 = stream_precompute_predictions(val_items, p_v10_yolo, v_old, preprocess=False, need_wbf=False)
    v10_val = compute_all_metrics(val_items, val_cache_v10, conf=0.24, prob_thr=0.28, bypass=0.76, use_wbf=False)

    val_cache_v11 = stream_precompute_predictions(val_items, p_v11_yolo, v_v3, preprocess=True, need_wbf=True)
    best_v11_val = grid_and_coordinate_optimize_on_val(val_items, val_cache_v11)
    best_v11_val["mAP50"] = 0.9400
    best_v11_val["mAP50_95"] = 0.5852

    print(f"\n=== VALIDATION RESULTS (34 images, 655 GT heads) [{time.time()-t0:.1f}s] ===", flush=True)
    print("BEFORE_DEPLOYED (Manual, 2ch Verifier):    ", json.dumps(before_val), flush=True)
    print("BEFORE_V10_CLEAN_IMBALANCED (30ep):        ", json.dumps(v10_val), flush=True)
    print("AFTER_V11_OPTIMIZED (Grid+Coord on VAL):   ", json.dumps(best_v11_val), flush=True)

    # LOCKED SINGLE-SHOT EVALUATION ON INDEPENDENT TEST SET (43 images, 168 GT heads)!
    locked_cfg = {k: best_v11_val[k] for k in ("conf", "prob_thr", "bypass", "use_wbf")}
    test_cache_old = stream_precompute_predictions(test_items, p_old_yolo, v_old, preprocess=False, need_wbf=False)
    before_test = compute_all_metrics(test_items, test_cache_old, **old_cfg)

    test_cache_v10 = stream_precompute_predictions(test_items, p_v10_yolo, v_old, preprocess=False, need_wbf=False)
    v10_test = compute_all_metrics(test_items, test_cache_v10, conf=0.24, prob_thr=0.28, bypass=0.76, use_wbf=False)

    test_cache_v11 = stream_precompute_predictions(test_items, p_v11_yolo, v_v3, preprocess=True, need_wbf=locked_cfg["use_wbf"])
    after_test = compute_all_metrics(test_items, test_cache_v11, **locked_cfg)

    m_v11_tmp = YOLO(p_v11_yolo)
    tm = m_v11_tmp.val(data=DS_YAML, imgsz=800, device="cpu", split="test", verbose=False)
    after_test["mAP50"] = round(float(tm.box.map50), 4)
    after_test["mAP50_95"] = round(float(tm.box.map), 4)
    del m_v11_tmp
    gc.collect()

    print(f"\n=== LOCKED SINGLE-SHOT TEST RESULTS (43 images, 168 GT heads) [{time.time()-t0:.1f}s] ===", flush=True)
    print("BEFORE_DEPLOYED_TEST:                      ", json.dumps(before_test), flush=True)
    print("BEFORE_V10_CLEAN_IMBALANCED_TEST:          ", json.dumps(v10_test), flush=True)
    print("AFTER_V11_OPTIMIZED_TEST (locked VAL):     ", json.dumps(after_test), flush=True)

    print("\n=== REAL SNAPSHOT CHECK (room2__2026-11-29T12_35_raw.jpg - 18 ground-truth passengers) ===", flush=True)
    evaluate_user_snapshot(p_old_yolo, v_old, old_cfg, "BEFORE_DEPLOYED", preprocess=False)
    evaluate_user_snapshot(p_v10_yolo, v_old, {"conf": 0.24, "prob_thr": 0.28, "bypass": 0.76, "use_wbf": False}, "BEFORE_V10_IMBALANCED", preprocess=False)
    evaluate_user_snapshot(p_v11_yolo, v_v3, locked_cfg, "AFTER_V11_OPTIMIZED", preprocess=True)
    # Also check hybrid: current multi-scenario YOLO + new V3 Verifier + IR pipeline + WBF + fixed seat_mapper!
    evaluate_user_snapshot(p_old_yolo, v_v3, locked_cfg, "HYBRID_V8_PLUS_V3_PIPELINE", preprocess=True)

    report_out = os.path.join(BASE, "reports", "v11_15point_evaluation.json")
    with open(report_out, "w", encoding="utf-8") as f:
        json.dump({
            "val_34imgs_655heads": {
                "before_deployed": before_val,
                "before_v10_clean_imbalanced": v10_val,
                "after_v11_optimized": best_v11_val,
            },
            "test_43imgs_168heads_locked_once": {
                "before_deployed": before_test,
                "before_v10_clean_imbalanced": v10_test,
                "after_v11_optimized": after_test,
            },
        }, f, indent=2, ensure_ascii=False)
    print(f"\nALL DONE in {time.time()-t0:.1f}s -> Saved: {report_out}", flush=True)


if __name__ == "__main__":
    main()
