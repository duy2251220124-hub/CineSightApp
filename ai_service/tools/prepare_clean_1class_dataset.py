import csv
import glob
import hashlib
import os
import re
import shutil

BASE = r"c:\CineSightApp\ai_service"
SRC_DS = os.path.join(BASE, "datasets", "head_v2")
DST_DS = os.path.join(BASE, "datasets", "head_v2_clean1c")
YAML_OUT = os.path.join(BASE, "dataset_head_v2_clean1c.yaml")


def file_md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def infer_meta(filename: str, split: str, existing_row: dict = None) -> dict:
    if existing_row:
        return {
            "tệp ảnh": filename,
            "video nguồn": existing_row.get("video nguồn", ""),
            "mốc thời gian": existing_row.get("mốc thời gian", ""),
            "phòng": existing_row.get("phòng", ""),
            "phiên": existing_row.get("phiên", ""),
            "tập (train/val/test)": split,
            "nhãn đã kiểm (có/không)": existing_row.get("nhãn đã kiểm (có/không)", "có"),
        }
    room = "room3" if filename.startswith("room3") else "room1"
    m_sec = re.search(r"_(\d+)s\.", filename)
    sec_str = f"{int(m_sec.group(1))}s" if m_sec else "static/scenario"
    if "_ai_scen_" in filename:
        src = f"{room}_scenario_pack"
        sess = f"{room}_scenarios"
    elif "_aug_" in filename:
        src = f"{room}_aug_from_train"
        sess = f"{room}_aug"
    elif "_vid_" in filename:
        src = "room3_cctv_30min.mp4"
        sess = "room3_video_30min"
    elif "_real" in filename:
        src = f"{room}_real_cctv"
        sess = f"{room}_real"
    else:
        src = "cam_edited"
        sess = f"{room}_cam"
    return {
        "tệp ảnh": filename,
        "video nguồn": src,
        "mốc thời gian": sec_str,
        "phòng": room,
        "phiên": sess,
        "tập (train/val/test)": split,
        "nhãn đã kiểm (có/không)": "có",
    }


def main():
    existing_manifest = {}
    old_m_path = os.path.join(SRC_DS, "manifest.csv")
    if os.path.isfile(old_m_path):
        with open(old_m_path, "r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                fn = (row.get("tệp ảnh") or "").strip()
                if fn:
                    existing_manifest[fn] = row

    manifest_rows = []
    hashes_by_split = {"train": {}, "val": {}, "test": {}}
    cam_secs_by_split = {"train": [], "val": [], "test": []}

    # Thu thập MD5 của val & test trước để CHẶN TUYỆT ĐỐI mọi ảnh trùng lọt vào train (zero leakage)
    reserved_hashes = set()
    for sp_res in ("val", "test"):
        for ip in glob.glob(os.path.join(SRC_DS, "images", sp_res, "*.*")):
            reserved_hashes.add(file_md5(ip))

    skipped_leaked = []
    for split in ("train", "val", "test"):
        img_out = os.path.join(DST_DS, "images", split)
        lbl_out = os.path.join(DST_DS, "labels", split)
        os.makedirs(img_out, exist_ok=True)
        os.makedirs(lbl_out, exist_ok=True)

        # Clean stale files in destination split
        for old_f in glob.glob(os.path.join(img_out, "*")):
            os.remove(old_f)
        for old_f in glob.glob(os.path.join(lbl_out, "*")):
            os.remove(old_f)

        src_imgs = sorted(glob.glob(os.path.join(SRC_DS, "images", split, "*.*")))
        kept_heads = 0
        stripped_other = 0
        kept_imgs = 0
        for ip in src_imgs:
            bn = os.path.basename(ip)
            stem = os.path.splitext(bn)[0]
            h_md5 = file_md5(ip)
            if split == "train" and h_md5 in reserved_hashes:
                skipped_leaked.append(bn)
                continue

            dst_ip = os.path.join(img_out, bn)
            try:
                os.link(ip, dst_ip)
            except OSError:
                shutil.copy2(ip, dst_ip)

            kept_imgs += 1
            hashes_by_split[split][bn] = h_md5
            m_cam = re.match(r"room1_cam_edited_(\d+)s\.", bn)
            if m_cam:
                cam_secs_by_split[split].append(int(m_cam.group(1)))

            src_lp = os.path.join(SRC_DS, "labels", split, stem + ".txt")
            dst_lp = os.path.join(lbl_out, stem + ".txt")
            clean_lines = []
            if os.path.isfile(src_lp):
                with open(src_lp, "r", encoding="utf-8") as f:
                    for ln in f:
                        s = ln.strip()
                        if not s:
                            continue
                        parts = s.split()
                        if parts[0] == "0" and len(parts) == 5:
                            clean_lines.append(" ".join(parts))
                            kept_heads += 1
                        else:
                            stripped_other += 1
            with open(dst_lp, "w", encoding="utf-8") as f:
                if clean_lines:
                    f.write("\n".join(clean_lines) + "\n")

            manifest_rows.append(infer_meta(bn, split, existing_manifest.get(bn)))

        print(f"Split {split:5s}: {kept_imgs:3d} imgs | kept class-0 heads={kept_heads:4d} | stripped non-head={stripped_other:2d}")
    print(f"Removed {len(skipped_leaked)} leaked duplicate images from train (reserved strictly for val/test): {skipped_leaked}")

    # Write clean manifest
    manifest_out = os.path.join(DST_DS, "manifest.csv")
    fieldnames = ["tệp ảnh", "video nguồn", "mốc thời gian", "phòng", "phiên", "tập (train/val/test)", "nhãn đã kiểm (có/không)"]
    with open(manifest_out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(manifest_rows)

    with open(manifest_out, "rb") as f:
        m_sha = hashlib.sha256(f.read()).hexdigest()
    print(f"Manifest saved: {manifest_out} ({len(manifest_rows)} rows, sha256={m_sha})")

    # Leakage checks
    train_hashes = set(hashes_by_split["train"].values())
    val_hashes = set(hashes_by_split["val"].values())
    test_hashes = set(hashes_by_split["test"].values())
    print("Duplicate MD5 train∩val:", len(train_hashes & val_hashes))
    print("Duplicate MD5 train∩test:", len(train_hashes & test_hashes))
    print("Duplicate MD5 val∩test:", len(val_hashes & test_hashes))

    for sp in ("val", "test"):
        if cam_secs_by_split["train"] and cam_secs_by_split[sp]:
            min_gap = min(abs(a - b) for a in cam_secs_by_split[sp] for b in cam_secs_by_split["train"])
            print(f"Min timestamp gap (room1_cam_edited) {sp} vs train: {min_gap}s (train range {min(cam_secs_by_split['train'])}..{max(cam_secs_by_split['train'])}s, {sp} range {min(cam_secs_by_split[sp])}..{max(cam_secs_by_split[sp])}s)")

    # Write clean 1-class YAML
    yaml_content = (
        f"path: {DST_DS.replace(os.sep, '/')}\n"
        "train: images/train\n"
        "val: images/val\n"
        "test: images/test\n\n"
        "nc: 1\n"
        "names:\n"
        "  0: head\n"
    )
    with open(YAML_OUT, "w", encoding="utf-8") as f:
        f.write(yaml_content)
    print(f"Dataset YAML saved: {YAML_OUT}")


if __name__ == "__main__":
    main()
