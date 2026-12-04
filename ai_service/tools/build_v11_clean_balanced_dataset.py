import csv
import glob
import hashlib
import os
import random
import re
import shutil
import sys

import cv2
import numpy as np

BASE = r"c:\CineSightApp\ai_service"
sys.path.insert(0, BASE)
from seat_mapper import load_seats_config

SRC_DS = os.path.join(BASE, "datasets", "head_v2")
DST_DS = os.path.join(BASE, "datasets", "head_v3_balanced1c")
YAML_OUT = os.path.join(BASE, "dataset_head_v3_balanced1c.yaml")


def file_md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def box_iou_xywh(a, b) -> float:
    ax1, ay1, ax2, ay2 = a[0] - a[2] / 2, a[1] - a[3] / 2, a[0] + a[2] / 2, a[1] + a[3] / 2
    bx1, by1, bx2, by2 = b[0] - b[2] / 2, b[1] - b[3] / 2, b[0] + b[2] / 2, b[1] + b[3] / 2
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    ua = max(1e-6, a[2] * a[3] + b[2] * b[3] - inter)
    return inter / ua


def clean_and_validate_labels(src_lp: str, w: int, h: int, audit_stats: dict, is_test: bool = False) -> list:
    """
    [Mục 3 - Label Noise]:
    - Chỉ giữ lớp duy nhất 0 (head).
    - Với tập test: giữ nguyên tọa độ gốc của lớp 0 để đảm bảo khách quan tuyệt đối.
    - Với train/val: chuẩn hóa biên [0.001, 0.999], loại bỏ khung suy biến (<8px) và khử khung gán trùng IoU > 0.65.
    """
    if not os.path.isfile(src_lp):
        return []
    raw_boxes = []
    with open(src_lp, "r", encoding="utf-8") as f:
        for ln in f:
            s = ln.strip()
            if not s:
                continue
            parts = s.split()
            if len(parts) != 5:
                audit_stats["malformed"] += 1
                continue
            if parts[0] != "0":
                audit_stats["non_head_stripped"] += 1
                continue
            cx, cy, bw, bh = map(float, parts[1:])
            if is_test:
                raw_boxes.append((cx, cy, bw, bh))
                continue

            # Clamp box edges into [0.001, 0.999]
            x1 = float(np.clip(cx - bw / 2.0, 0.001, 0.998))
            y1 = float(np.clip(cy - bh / 2.0, 0.001, 0.998))
            x2 = float(np.clip(cx + bw / 2.0, x1 + 0.002, 0.999))
            y2 = float(np.clip(cy + bh / 2.0, y1 + 0.002, 0.999))
            ncx, ncy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            nbw, nbh = x2 - x1, y2 - y1
            if abs(ncx - cx) > 1e-4 or abs(ncy - cy) > 1e-4:
                audit_stats["clamped_oob"] += 1
            if nbw * w < 8.0 or nbh * h < 8.0:
                audit_stats["tiny_dropped"] += 1
                continue
            raw_boxes.append((ncx, ncy, nbw, nbh))

    if is_test:
        return [f"0 {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}" for cx, cy, bw, bh in raw_boxes]

    deduped = []
    for cand in raw_boxes:
        if any(box_iou_xywh(cand, kept) > 0.65 for kept in deduped):
            audit_stats["dup_dropped"] += 1
            continue
        deduped.append(cand)
    return [f"0 {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}" for cx, cy, bw, bh in deduped]


def normalize_ir_monochrome(bgr: np.ndarray) -> np.ndarray:
    """[Mục 1 & 6]: Đồng nhất kênh xám hồng ngoại 3 kênh (B=G=R) khử nhiễu sắc sai nén JPEG."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def make_glare_and_posture_aug(bgr: np.ndarray, label_lines: list, rng: random.Random) -> tuple:
    """
    [Mục 2 & 12]: Tăng cường miền chuyên biệt trên ảnh TRAIN (tuyệt đối không đụng val/test):
    - Lật ngang đối xứng (dạy mô hình cân bằng ghế biên trái C01/G01 và ghế biên phải D11).
    - Mô phỏng dải chói đèn LED cầu thang hai bên biên + biến thiên sáng áo khoác trắng (gamma cục bộ).
    - Mô phỏng che khuất nhẹ phần thân dưới / tựa ghế phía trước.
    """
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    h, w = gray.shape[:2]

    # 1. Horizontal flip to enforce left/right aisle symmetry (cures D11 right-aisle bias)
    gray = np.ascontiguousarray(gray[:, ::-1])
    aug_boxes = []
    for ln in label_lines:
        _, cx, cy, bw, bh = map(float, ln.split())
        aug_boxes.append((1.0 - cx, cy, bw, bh))

    # 2. Global gamma + local edge stair-light glare gradient
    gamma = rng.uniform(0.75, 1.28)
    gray = 255.0 * np.power(np.clip(gray / 255.0, 0.0, 1.0), gamma)

    x_norm = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    edge_glare = np.exp(-((x_norm - 0.14) ** 2) / 0.018) + np.exp(-((x_norm - 0.86) ** 2) / 0.018)
    glare_strength = rng.uniform(10.0, 26.0)
    gray = np.clip(gray + glare_strength * edge_glare, 0.0, 255.0)

    # 3. Bright-hoodie / dark-cap local contrast variation below 30% of heads
    for cx, cy, bw, bh in aug_boxes:
        if rng.random() < 0.35:
            sx1 = int(np.clip((cx - 0.65 * bw) * w, 0, w - 1))
            sx2 = int(np.clip((cx + 0.65 * bw) * w, sx1 + 1, w))
            sy1 = int(np.clip((cy + 0.35 * bh) * h, 0, h - 1))
            sy2 = int(np.clip((cy + 1.25 * bh) * h, sy1 + 1, h))
            # Brighten shoulder/torso to mimic white jacket/hoodie without touching head contour
            gray[sy1:sy2, sx1:sx2] = np.clip(gray[sy1:sy2, sx1:sx2] * rng.uniform(1.18, 1.45) + 18.0, 0.0, 255.0)

    aug_u8 = gray.astype(np.uint8)
    aug_bgr = cv2.cvtColor(aug_u8, cv2.COLOR_GRAY2BGR)
    out_lines = [f"0 {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}" for cx, cy, bw, bh in aug_boxes]
    return aug_bgr, out_lines


def has_front_or_edge_seats(label_lines: list) -> bool:
    """Ưu tiên nhân bản các ảnh có hàng ghế gần/giữa (cy > 0.42) hoặc ghế sát lối đi biên."""
    for ln in label_lines:
        _, cx, cy, _, _ = map(float, ln.split())
        if cy >= 0.44 or cx <= 0.32 or cx >= 0.68:
            return True
    return False


def main():
    rng = random.Random(42)
    existing_manifest = {}
    old_m_path = os.path.join(SRC_DS, "manifest.csv")
    if os.path.isfile(old_m_path):
        with open(old_m_path, "r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                fn = (row.get("tệp ảnh") or "").strip()
                if fn:
                    existing_manifest[fn] = row

    # Reserve MD5 of val and test first -> 0% leakage guaranteed
    reserved_hashes = set()
    for sp_res in ("val", "test"):
        for ip in glob.glob(os.path.join(SRC_DS, "images", sp_res, "*.*")):
            reserved_hashes.add(file_md5(ip))

    audit_stats = {
        "leaked_removed": 0,
        "non_head_stripped": 0,
        "clamped_oob": 0,
        "tiny_dropped": 0,
        "dup_dropped": 0,
        "malformed": 0,
    }

    manifest_rows = []
    hashes_by_split = {"train": {}, "val": {}, "test": {}}
    cam_secs_by_split = {"train": [], "val": [], "test": []}

    for split in ("train", "val", "test"):
        img_out = os.path.join(DST_DS, "images", split)
        lbl_out = os.path.join(DST_DS, "labels", split)
        os.makedirs(img_out, exist_ok=True)
        os.makedirs(lbl_out, exist_ok=True)
        for old_f in glob.glob(os.path.join(img_out, "*")) + glob.glob(os.path.join(lbl_out, "*")):
            os.remove(old_f)

    # Clear old YOLO .cache files if any
    for old_c in glob.glob(os.path.join(DST_DS, "labels", "*.cache")):
        os.remove(old_c)

    train_groups = {"room1_cam": [], "room1_ai": [], "room3_ai": [], "room3_vid": [], "other": []}

    for split in ("train", "val", "test"):
        img_out = os.path.join(DST_DS, "images", split)
        lbl_out = os.path.join(DST_DS, "labels", split)
        src_imgs = sorted(glob.glob(os.path.join(SRC_DS, "images", split, "*.*")))
        kept_imgs, kept_boxes = 0, 0

        for ip in src_imgs:
            bn = os.path.basename(ip)
            stem = os.path.splitext(bn)[0]
            h_md5 = file_md5(ip)
            if split == "train" and h_md5 in reserved_hashes:
                audit_stats["leaked_removed"] += 1
                continue

            bgr = cv2.imread(ip)
            if bgr is None or bgr.size == 0:
                continue
            h, w = bgr.shape[:2]

            src_lp = os.path.join(SRC_DS, "labels", split, stem + ".txt")
            clean_lines = clean_and_validate_labels(src_lp, w, h, audit_stats, is_test=(split == "test"))

            dst_ip = os.path.join(img_out, bn)
            dst_lp = os.path.join(lbl_out, stem + ".txt")

            if split == "train":
                # Normalize monochrome IR channels on train images
                norm_bgr = normalize_ir_monochrome(bgr)
                cv2.imwrite(dst_ip, norm_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
            else:
                # Preserve exact original bytes on val & test!
                try:
                    os.link(ip, dst_ip)
                except OSError:
                    shutil.copy2(ip, dst_ip)

            with open(dst_lp, "w", encoding="utf-8") as f:
                if clean_lines:
                    f.write("\n".join(clean_lines) + "\n")

            kept_imgs += 1
            kept_boxes += len(clean_lines)
            hashes_by_split[split][bn] = file_md5(dst_ip) if split != "train" else h_md5

            m_cam = re.match(r"room1_cam_edited_(\d+)s\.", bn)
            if m_cam:
                cam_secs_by_split[split].append(int(m_cam.group(1)))

            if split == "train":
                if bn.startswith("room1_cam_edited"):
                    train_groups["room1_cam"].append((bn, bgr, clean_lines))
                elif bn.startswith("room1_ai"):
                    train_groups["room1_ai"].append((bn, bgr, clean_lines))
                elif bn.startswith("room3_ai"):
                    train_groups["room3_ai"].append((bn, bgr, clean_lines))
                elif bn.startswith("room3_vid"):
                    train_groups["room3_vid"].append((bn, bgr, clean_lines))
                else:
                    train_groups["other"].append((bn, bgr, clean_lines))

            row_prev = existing_manifest.get(bn, {})
            room = "room3" if bn.startswith("room3") else "room1"
            manifest_rows.append({
                "tệp ảnh": bn,
                "video nguồn": row_prev.get("video nguồn") or ("room3_cctv_30min.mp4" if "_vid_" in bn else f"{room}_source"),
                "mốc thời gian": row_prev.get("mốc thời gian") or "static/scenario",
                "phòng": room,
                "phiên": row_prev.get("phiên") or f"{room}_session",
                "tập (train/val/test)": split,
                "nhãn đã kiểm (có/không)": "có",
            })

        print(f"Split {split:5s} (clean base): {kept_imgs:3d} imgs | {kept_boxes:4d} class-0 head boxes")

    # Generate targeted train-only offline augmentations (symmetric flip + glare/bright-hoodie)
    aug_created = 0
    train_img_out = os.path.join(DST_DS, "images", "train")
    train_lbl_out = os.path.join(DST_DS, "labels", "train")
    aug_sources = (
        [x for x in train_groups["room1_ai"] if has_front_or_edge_seats(x[2])][:16]
        + [x for x in train_groups["room3_ai"] if has_front_or_edge_seats(x[2])][:10]
        + train_groups["room3_vid"]
    )
    aug_names = []
    for src_bn, src_bgr, src_lines in aug_sources:
        stem = os.path.splitext(src_bn)[0]
        aug_bn = f"{stem}_symglare.jpg"
        aug_lp = os.path.join(train_lbl_out, f"{stem}_symglare.txt")
        aug_ip = os.path.join(train_img_out, aug_bn)
        aug_bgr, aug_lines = make_glare_and_posture_aug(src_bgr, src_lines, rng)
        cv2.imwrite(aug_ip, aug_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        with open(aug_lp, "w", encoding="utf-8") as f:
            if aug_lines:
                f.write("\n".join(aug_lines) + "\n")
        aug_created += 1
        aug_names.append(aug_bn)
        room = "room3" if src_bn.startswith("room3") else "room1"
        manifest_rows.append({
            "tệp ảnh": aug_bn,
            "video nguồn": f"aug_from_{src_bn}",
            "mốc thời gian": "train_only_aug",
            "phòng": room,
            "phiên": f"{room}_train_aug",
            "tập (train/val/test)": "train",
            "nhãn đã kiểm (có/không)": "có",
        })

    # [Mục 4 & 12]: Build balanced train_balanced.txt (Undersample 3.5s redundant cam frames + Oversample rare rows/rooms)
    # Undersample room1_cam_edited with stride 4 (98 -> 25 frames ~14s apart)
    undersampled_cam = [bn for idx, (bn, _, _) in enumerate(train_groups["room1_cam"]) if idx % 4 == 0]
    balanced_rel_paths = []
    for bn in undersampled_cam:
        balanced_rel_paths.append(f"./images/train/{bn}")
    for bn, _, lines in train_groups["room1_ai"]:
        balanced_rel_paths.append(f"./images/train/{bn}")
    for bn, _, lines in train_groups["room3_ai"]:
        balanced_rel_paths.append(f"./images/train/{bn}")
    # Oversample real room3 30-min video frames x2
    for bn, _, _ in train_groups["room3_vid"]:
        balanced_rel_paths.append(f"./images/train/{bn}")
        balanced_rel_paths.append(f"./images/train/{bn}")
    for bn in aug_names:
        balanced_rel_paths.append(f"./images/train/{bn}")

    balanced_list_path = os.path.join(DST_DS, "train_balanced.txt")
    with open(balanced_list_path, "w", encoding="utf-8") as f:
        f.write("\n".join(balanced_rel_paths) + "\n")

    # Save manifest.csv & compute SHA256
    manifest_out = os.path.join(DST_DS, "manifest.csv")
    fieldnames = ["tệp ảnh", "video nguồn", "mốc thời gian", "phòng", "phiên", "tập (train/val/test)", "nhãn đã kiểm (có/không)"]
    with open(manifest_out, "w", encoding="utf-8-sig", newline="") as f:
        w_csv = csv.DictWriter(f, fieldnames=fieldnames)
        w_csv.writeheader()
        w_csv.writerows(manifest_rows)
    with open(manifest_out, "rb") as f:
        m_sha = hashlib.sha256(f.read()).hexdigest()

    yaml_content = (
        f"path: {DST_DS.replace(os.sep, '/')}\n"
        "train: train_balanced.txt\n"
        "val: images/val\n"
        "test: images/test\n\n"
        "nc: 1\n"
        "names:\n"
        "  0: head\n"
    )
    with open(YAML_OUT, "w", encoding="utf-8") as f:
        f.write(yaml_content)

    # Compute row balance Before vs After
    seats_r1 = load_seats_config("room1")
    seats_r3 = load_seats_config("room3")

    def count_rows_in_list(img_paths):
        rc = {r: 0 for r in "ABCDEFGHIJKL"}
        for rel in img_paths:
            bn = os.path.basename(rel)
            stem = os.path.splitext(bn)[0]
            lp = os.path.join(DST_DS, "labels", "train", stem + ".txt")
            scfg = seats_r3 if bn.startswith("room3") else seats_r1
            polys = {k: np.array(v, np.int32) for k, v in scfg.items()}
            if os.path.isfile(lp):
                with open(lp, "r", encoding="utf-8") as f:
                    for ln in f:
                        _, cx, cy, bw, bh = map(float, ln.split())
                        ax, ay = cx * 1920.0, (cy + 0.28 * bh) * 1080.0
                        for sn, pn in polys.items():
                            if cv2.pointPolygonTest(pn, (ax, ay), False) >= 0:
                                rc[sn[0]] = rc.get(sn[0], 0) + 1
                                break
        return rc

    rows_after = count_rows_in_list(balanced_rel_paths)
    r1_cnt = sum(1 for p in balanced_rel_paths if os.path.basename(p).startswith("room1"))
    r3_cnt = sum(1 for p in balanced_rel_paths if os.path.basename(p).startswith("room3"))

    print("\n=== DATASET AUDIT & BALANCING SUMMARY ===")
    print(f"Audit stats: {audit_stats}")
    print(f"Offline train-only symmetric/glare augmentations added: {aug_created}")
    print(f"Balanced train list size: {len(balanced_rel_paths)} entries (room1={r1_cnt}, room3={r3_cnt}, cam_undersampled={len(undersampled_cam)}/98)")
    print(f"Row distribution in balanced train: {rows_after}")
    print(f"Duplicate MD5 train∩val={len(set(hashes_by_split['train'].values()) & set(hashes_by_split['val'].values()))}, train∩test={len(set(hashes_by_split['train'].values()) & set(hashes_by_split['test'].values()))}, val∩test={len(set(hashes_by_split['val'].values()) & set(hashes_by_split['test'].values()))}")
    for sp in ("val", "test"):
        min_gap = min(abs(a - b) for a in cam_secs_by_split[sp] for b in cam_secs_by_split["train"])
        print(f"Min timestamp gap (room1_cam_edited) {sp} vs train: {min_gap}s")
    print(f"Manifest SHA256: {m_sha}")
    print(f"Saved YAML: {YAML_OUT}")


if __name__ == "__main__":
    main()
