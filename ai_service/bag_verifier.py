import os
import cv2
import numpy as np
import torch
import torch.nn as nn


_CONTEXT_REVIEW_MIN_CONF = 0.35


def extract_context_tensor(gray_img: np.ndarray, x1: float, y1: float, x2: float, y2: float, out_size: int = 64) -> np.ndarray:
    """
    [Legacy V1/V2 - 2 kênh]: Giữ tương thích ngược cho trọng số head_vs_bag_verifier.pt cũ.
    - Kênh 0: Vùng ảnh xám mở rộng chia 255.0.
    - Kênh 1: Mặt nạ nhị phân khung ứng viên.
    """
    h, w = gray_img.shape[:2]
    bw = max(4.0, float(x2 - x1))
    bh = max(4.0, float(y2 - y1))

    cx1 = int(round(x1 - 0.55 * bw))
    cx2 = int(round(x2 + 0.55 * bw))
    cy1 = int(round(y1 - 0.35 * bh))
    cy2 = int(round(y2 + 1.15 * bh))

    crop_w = max(4, cx2 - cx1)
    crop_h = max(4, cy2 - cy1)

    pad_l = max(0, -cx1)
    pad_t = max(0, -cy1)
    pad_r = max(0, cx2 - w)
    pad_b = max(0, cy2 - h)

    sx1, sy1 = max(0, cx1), max(0, cy1)
    sx2, sy2 = min(w, cx2), min(h, cy2)

    sub = gray_img[sy1:sy2, sx1:sx2]
    if sub.size == 0:
        crop = np.zeros((crop_h, crop_w), dtype=np.uint8)
    elif pad_l or pad_t or pad_r or pad_b:
        crop = cv2.copyMakeBorder(sub, pad_t, pad_b, pad_l, pad_r, cv2.BORDER_REPLICATE)
    else:
        crop = sub

    crop_resized = cv2.resize(crop, (out_size, out_size), interpolation=cv2.INTER_LINEAR)
    ch0 = crop_resized.astype(np.float32) / 255.0

    mask = np.zeros((out_size, out_size), dtype=np.float32)
    mx1 = int(np.clip(round(((x1 - cx1) / crop_w) * out_size), 0, out_size - 1))
    mx2 = int(np.clip(round(((x2 - cx1) / crop_w) * out_size), mx1 + 1, out_size))
    my1 = int(np.clip(round(((y1 - cy1) / crop_h) * out_size), 0, out_size - 1))
    my2 = int(np.clip(round(((y2 - cy1) / crop_h) * out_size), my1 + 1, out_size))
    mask[my1:my2, mx1:mx2] = 1.0

    return np.stack([ch0, mask], axis=0)


def extract_structural_context_tensor(
    gray_img: np.ndarray, x1: float, y1: float, x2: float, y2: float,
    out_size: int = 64, *, normalize_core: bool = False,
) -> np.ndarray:
    """
    [V3 - Feature Engineering 4 kênh bất biến độ sáng (Mục 5)]:
    Khắc phục triệt để lỗi 'Brightness Shortcut' khiến khách mặc hoodie trắng/xám sáng màu (G06, D11)
    bị nhầm thành lưng ghế trống màu trắng dưới đèn hồng ngoại:
    - Kênh 0 (Local Z-score Luminance): Chuẩn hóa trung bình & độ lệch chuẩn cục bộ qua tanh -> bất biến màu áo sáng/tối.
    - Kênh 1 (Sobel Structural Edge Magnitude): Biên độ đạo hàm bậc nhất sqrt(Gx^2 + Gy^2) chuẩn hóa ->
      làm nổi bật đường viền vòm đầu - cổ - hai vai so với cạnh ngang phẳng của tựa ghế trống.
    - Kênh 2 (Candidate Box Mask): Mặt nạ nhị phân đánh dấu khung ứng viên trong vùng ngữ cảnh mở rộng.
    - Kênh 3 (Perspective Row Prior): Tọa độ dọc chuẩn hóa y_center / H mã hóa tỷ lệ phối cảnh xa - gần.
    """
    h, w = gray_img.shape[:2]
    bw = max(4.0, float(x2 - x1))
    bh = max(4.0, float(y2 - y1))

    cx1 = int(round(x1 - 0.55 * bw))
    cx2 = int(round(x2 + 0.55 * bw))
    cy1 = int(round(y1 - 0.35 * bh))
    cy2 = int(round(y2 + 1.15 * bh))

    crop_w = max(4, cx2 - cx1)
    crop_h = max(4, cy2 - cy1)

    pad_l = max(0, -cx1)
    pad_t = max(0, -cy1)
    pad_r = max(0, cx2 - w)
    pad_b = max(0, cy2 - h)

    sx1, sy1 = max(0, cx1), max(0, cy1)
    sx2, sy2 = min(w, cx2), min(h, cy2)

    sub = gray_img[sy1:sy2, sx1:sx2]
    if sub.size == 0:
        crop = np.zeros((crop_h, crop_w), dtype=np.uint8)
    elif pad_l or pad_t or pad_r or pad_b:
        crop = cv2.copyMakeBorder(sub, pad_t, pad_b, pad_l, pad_r, cv2.BORDER_REPLICATE)
    else:
        crop = sub

    crop_f = cv2.resize(crop, (out_size, out_size), interpolation=cv2.INTER_LINEAR).astype(np.float32)

    gx = cv2.Sobel(crop_f, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(crop_f, cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.magnitude(gx, gy)

    # Kênh 2: Candidate Box Mask
    mask = np.zeros((out_size, out_size), dtype=np.float32)
    mx1 = int(np.clip(round(((x1 - cx1) / crop_w) * out_size), 0, out_size - 1))
    mx2 = int(np.clip(round(((x2 - cx1) / crop_w) * out_size), mx1 + 1, out_size))
    my1 = int(np.clip(round(((y1 - cy1) / crop_h) * out_size), 0, out_size - 1))
    my2 = int(np.clip(round(((y2 - cy1) / crop_h) * out_size), my1 + 1, out_size))
    mask[my1:my2, mx1:mx2] = 1.0

    # Khi kiểm tra lại, lấy chuẩn độ sáng và đường viền từ vùng đầu/vai.
    # Phần nền ngoài vùng lõi vẫn nằm trong ảnh đưa vào mạng.
    luminance_reference, edge_reference = crop_f, grad
    if normalize_core:
        core = (
            slice(max(0, my1 - 2), min(out_size, my2 + 8)),
            slice(max(0, mx1 - 3), min(out_size, mx2 + 3)),
        )
        luminance_reference, edge_reference = crop_f[core], grad[core]
    mean_val = float(luminance_reference.mean())
    std_val = float(luminance_reference.std())
    ch0_z = 0.5 * (np.tanh((crop_f - mean_val) / (std_val + 10.0)) + 1.0)
    g_scale = float(np.percentile(edge_reference, 95)) + 12.0
    ch1_edge = np.clip(grad / g_scale, 0.0, 1.0)

    # Kênh 3: Perspective vertical coordinate prior (0 = đỉnh rạp xa, 1 = sát màn hình gần)
    y_norm = float(np.clip(((y1 + y2) * 0.5) / max(1.0, float(h)), 0.0, 1.0))
    ch3_persp = np.full((out_size, out_size), y_norm, dtype=np.float32)

    return np.stack([ch0_z.astype(np.float32), ch1_edge.astype(np.float32), mask, ch3_persp], axis=0)


class HeadVsBagNet(nn.Module):
    """[Legacy 2-channel CNN] Giữ tương thích ngược cho trọng số cũ."""

    def __init__(self):
        super().__init__()
        self.features = nn.Sequential(
            nn.Conv2d(2, 24, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(24),
            nn.ReLU(inplace=True),
            nn.MaxPool2d(2),

            nn.Conv2d(24, 48, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(48),
            nn.ReLU(inplace=True),
            nn.MaxPool2d(2),

            nn.Conv2d(48, 96, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(96),
            nn.ReLU(inplace=True),
            nn.MaxPool2d(2),

            nn.Conv2d(96, 128, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(128),
            nn.ReLU(inplace=True),
            nn.AdaptiveAvgPool2d((2, 2)),
        )
        self.classifier = nn.Sequential(
            nn.Flatten(),
            nn.Dropout(0.25),
            nn.Linear(128 * 4, 64),
            nn.ReLU(inplace=True),
            nn.Dropout(0.15),
            nn.Linear(64, 1),
        )

    def forward(self, x):
        return self.classifier(self.features(x)).squeeze(-1)


class SEBlock(nn.Module):
    """Squeeze-and-Excitation Attention tự động ưu tiên kênh biên hình thái Sobel hơn độ sáng."""

    def __init__(self, channels: int, reduction: int = 4):
        super().__init__()
        mid = max(8, channels // reduction)
        self.fc = nn.Sequential(
            nn.AdaptiveAvgPool2d(1),
            nn.Flatten(),
            nn.Linear(channels, mid),
            nn.SiLU(inplace=True),
            nn.Linear(mid, channels),
            nn.Sigmoid(),
        )

    def forward(self, x):
        w = self.fc(x).unsqueeze(-1).unsqueeze(-1)
        return x * w


class ResSEBlock(nn.Module):
    """Khối Residual + SE-Attention + Spatial Dropout chống overfitting (Mục 7 & 8), hạ mẫu ngay conv1 để tối ưu CPU."""

    def __init__(self, in_ch: int, out_ch: int, drop2d: float = 0.10):
        super().__init__()
        self.conv1 = nn.Conv2d(in_ch, out_ch, kernel_size=3, stride=2, padding=1, bias=False)
        self.bn1 = nn.BatchNorm2d(out_ch)
        self.act = nn.SiLU(inplace=True)
        self.conv2 = nn.Conv2d(out_ch, out_ch, kernel_size=3, padding=1, bias=False)
        self.bn2 = nn.BatchNorm2d(out_ch)
        self.se = SEBlock(out_ch)
        self.skip = nn.Sequential(
            nn.AvgPool2d(2),
            nn.Conv2d(in_ch, out_ch, kernel_size=1, bias=False),
            nn.BatchNorm2d(out_ch),
        )
        self.drop = nn.Dropout2d(drop2d) if drop2d > 0 else nn.Identity()

    def forward(self, x):
        identity = self.skip(x)
        out = self.act(self.bn1(self.conv1(x)))
        out = self.bn2(self.conv2(out))
        out = self.se(out)
        out = self.act(out + identity)
        return self.drop(out)


class HeadVsBagNetV3(nn.Module):
    """
    [V3 Architecture - Mục 5, 7, 8]:
    Mạng Residual SE-CNN đầu vào 4 kênh hình thái bất biến độ sáng, kèm SpatialDropout2d & Dropout mạnh.
    """

    def __init__(self):
        super().__init__()
        self.b1 = ResSEBlock(4, 24, drop2d=0.05)    # 32x32
        self.b2 = ResSEBlock(24, 48, drop2d=0.10)   # 16x16
        self.b3 = ResSEBlock(48, 96, drop2d=0.15)   # 8x8
        self.b4 = nn.Sequential(
            nn.Conv2d(96, 128, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(128),
            nn.SiLU(inplace=True),
            SEBlock(128),
            nn.AdaptiveAvgPool2d((2, 2)),  # Bảo toàn cấu trúc trên (đầu/tựa ghế) vs dưới (cổ/vai)
        )
        self.classifier = nn.Sequential(
            nn.Flatten(),
            nn.Dropout(0.35),
            nn.Linear(128 * 4, 64),
            nn.SiLU(inplace=True),
            nn.Dropout(0.25),
            nn.Linear(64, 1),
        )

    def forward(self, x):
        x = self.b1(x)
        x = self.b2(x)
        x = self.b3(x)
        x = self.b4(x)
        return self.classifier(x).squeeze(-1)


class HeadVsBagVerifier:
    """Bộ xác thực Tầng 2 (Stage 2 Context Verifier) tự động nhận diện kiến trúc 2 kênh hoặc 4 kênh V3."""

    def __init__(
        self, weights_path: str = None, prob_thresh: float = 0.215, high_conf_bypass: float = 0.71,
        *, _load_front_verifier: bool = True,
    ):
        if weights_path is None:
            v3_default = os.path.join(os.path.dirname(__file__), "models", "head_vs_bag_verifier_v3.pt")
            legacy_default = os.path.join(os.path.dirname(__file__), "models", "head_vs_bag_verifier.pt")
            weights_path = v3_default if os.path.isfile(v3_default) else legacy_default
        self.weights_path = weights_path
        self.prob_thresh = prob_thresh
        self.high_conf_bypass = high_conf_bypass
        self.model = None
        self.in_channels = 2
        self.front_verifier = None
        if os.path.isfile(self.weights_path):
            try:
                state = torch.load(self.weights_path, map_location="cpu", weights_only=True)
                if isinstance(state, dict) and "state_dict" in state:
                    if "prob_thresh" in state and prob_thresh == 0.28:
                        self.prob_thresh = float(state["prob_thresh"])
                    if "high_conf_bypass" in state and high_conf_bypass == 0.76:
                        self.high_conf_bypass = float(state["high_conf_bypass"])
                    state = state["state_dict"]
                first_w = next(iter(state.values()))
                if first_w.ndim == 4 and first_w.shape[1] == 4:
                    net = HeadVsBagNetV3()
                    self.in_channels = 4
                else:
                    net = HeadVsBagNet()
                    self.in_channels = 2
                net.load_state_dict(state)
                net.eval()
                self.model = net
                print(f"[OK] Đã tải bộ xác thực ngữ cảnh Đầu người vs Balo ({self.in_channels}ch): {self.weights_path}")
            except Exception as e:
                print(f"[CẢNH BÁO] Không tải được HeadVsBagVerifier ({self.weights_path}): {e}")
                self.model = None
        if _load_front_verifier and self.model is not None and self.in_channels == 4:
            legacy_path = os.path.join(os.path.dirname(self.weights_path), "head_vs_bag_verifier.pt")
            if os.path.isfile(legacy_path):
                legacy = HeadVsBagVerifier(legacy_path, _load_front_verifier=False)
                if legacy.model is not None and legacy.in_channels == 2:
                    self.front_verifier = legacy

    def score_boxes(self, img: np.ndarray, head_boxes: list, *, neutral_position: bool = False) -> list:
        """Chấm xác suất đầu người, có thể trung hòa kênh vị trí của bộ xác thực v3."""
        return self._score_boxes(img, head_boxes, neutral_position=neutral_position)

    @torch.no_grad()
    def _score_boxes(
        self, img: np.ndarray, head_boxes: list, *, neutral_position: bool = False, normalize_core: bool = False,
    ) -> list:
        if self.model is None or img is None or not head_boxes:
            return [1.0] * len(head_boxes)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
        if self.in_channels == 4:
            tensors = [extract_structural_context_tensor(gray, x1, y1, x2, y2, normalize_core=normalize_core)
                       for x1, y1, x2, y2, _ in head_boxes]
        else:
            tensors = [extract_context_tensor(gray, x1, y1, x2, y2) for x1, y1, x2, y2, _ in head_boxes]
        batch = torch.from_numpy(np.stack(tensors, axis=0))
        if neutral_position and self.in_channels == 4:
            batch[:, 3].fill_(0.45)
        logits = self.model(batch)
        probs = torch.sigmoid(logits).cpu().numpy()
        if probs.ndim == 0:
            return [float(probs.item())]
        return [float(p) for p in probs]

    def _review_at_different_scales(self, img: np.ndarray, head_boxes: list, threshold: float) -> list:
        # Scale around the same center so this review does not shift the mapped seat.
        scales = (0.82, 0.94, 1.06, 1.18)
        review_boxes = []
        for x1, y1, x2, y2, conf in head_boxes:
            for scale in scales:
                inset_x = (x2 - x1) * (1 - scale) * 0.5
                inset_y = (y2 - y1) * (1 - scale) * 0.5
                review_boxes.append((x1 + inset_x, y1 + inset_y, x2 - inset_x, y2 - inset_y, conf))
        scores = self._score_boxes(img, review_boxes, neutral_position=True, normalize_core=True)
        return [sum(prob >= threshold for prob in scores[start:start + len(scales)]) >= 2
                for start in range(0, len(scores), len(scales))]

    def _review_upper_part(self, img: np.ndarray, head_boxes: list, threshold: float) -> list:
        # Hai vùng cắt đều dịch lên để xác thực lại đầu nằm cao trong khung YOLO.
        scores = []
        for scale, shift in ((0.78, -0.18), (1.0, -0.23)):
            windows = []
            for x1, y1, x2, y2, conf in head_boxes:
                dx = (x2 - x1) * (1 - scale) / 2
                dy = (y2 - y1) * (1 - scale) / 2
                dy_shift = (y2 - y1) * shift
                windows.append((x1 + dx, y1 + dy + dy_shift, x2 - dx, y2 - dy + dy_shift, conf))
            scores.append(self.score_boxes(img, windows))
        return [min(first, second) >= threshold for first, second in zip(*scores)]

    def _review_shifted_context(self, img: np.ndarray, head_boxes: list, threshold: float) -> list:
        # Chấm lại trên cả hai trục để tránh giữ khung chỉ vì một vùng cắt tình cờ có điểm cao.
        windows = []
        offsets = ((-0.15, 0), (0.15, 0), (0, -0.15), (0, 0.15))
        for x1, y1, x2, y2, conf in head_boxes:
            width, height = x2 - x1, y2 - y1
            for dx, dy in offsets:
                windows.append((
                    x1 + (dx - 0.10) * width, y1 + (dy - 0.10) * height,
                    x2 + (dx + 0.10) * width, y2 + (dy + 0.10) * height, conf,
                ))
        scores = self._score_boxes(img, windows, neutral_position=True, normalize_core=True)
        return [
            max(scores[i:i + 2]) >= threshold and max(scores[i + 2:i + 4]) >= threshold
            for i in range(0, len(scores), len(offsets))
        ]

    def recover_front_heads(self, img: np.ndarray, head_boxes: list, *, weak: bool = False) -> list:
        if self.front_verifier is None or img is None:
            return []
        # Dùng cùng điểm neo với bộ gán ghế để giới hạn bộ xác thực phụ ở nửa gần camera.
        near = [box for box in head_boxes if box[1] + 0.78 * (box[3] - box[1]) >= img.shape[0] / 2]
        if not near:
            return []
        scores = self.front_verifier.score_boxes(img, near)
        if not weak:
            return [box for box, score in zip(near, scores) if score >= 0.80]

        # Khung sát ngưỡng cần cả điểm cao từ bộ phụ và xác nhận lại ngữ cảnh bằng v3.
        candidates = [box for box, score in zip(near, scores) if score >= 0.90]
        expanded = []
        for x1, y1, x2, y2, conf in candidates:
            dx, dy = (x2 - x1) / 4, (y2 - y1) / 4
            expanded.append((x1 - dx, y1 - dy, x2 + dx, y2 + dy, conf))
        rerated = self.score_boxes(img, expanded) if expanded else []
        return [box for box, score in zip(candidates, rerated) if score >= self.prob_thresh]

    @staticmethod
    def _upper_windows(boxes, scales, shifts, vertical_shift=-0.24):
        windows = []
        for x1, y1, x2, y2, conf in boxes:
            width, height = x2 - x1, y2 - y1
            for scale in scales:
                inset_x = (1 - scale) * width / 2
                inset_y = (1 - scale) * height / 2
                for shift in shifts:
                    dx, dy = shift * width, vertical_shift * height
                    windows.append((x1 + inset_x + dx, y1 + inset_y + dy,
                                    x2 - inset_x + dx, y2 - inset_y + dy, conf))
        return windows

    def _review_mirrored_upper_heads(self, img: np.ndarray, boxes: list, threshold: float) -> list:
        # Lượt chấm ảnh lật chỉ áp dụng cho khung yếu đã có hai phát hiện chồng khớp.
        shifts = (-0.18, 0.18)
        compact = self._upper_windows(boxes, (0.65, 0.80), shifts)
        scores = self.front_verifier.score_boxes(img, compact)
        supported = [box for i, box in enumerate(boxes)
                     if max(min(scores[4 * i], scores[4 * i + 2]),
                            min(scores[4 * i + 1], scores[4 * i + 3])) >= 0.98]
        if not supported:
            return []

        flipped = cv2.flip(img, 1)
        width = img.shape[1]
        mirrored = [(width - x2, y1, width - x1, y2, c) for x1, y1, x2, y2, c in supported]
        upper_scores, lower_scores = [
            self._score_boxes(flipped, self._upper_windows(mirrored, (1.4,), shifts, dy),
                              neutral_position=True, normalize_core=True)
            for dy in (-0.24, -0.12)
        ]
        return [box for i, box in enumerate(supported)
                if any(min(upper_scores[j], lower_scores[j]) >= threshold for j in (2 * i, 2 * i + 1))]

    def recover_upper_heads(self, img: np.ndarray, candidates: list) -> list:
        """Xác nhận lại phần trên của khung bị loại, giữ nguyên tọa độ để gán ghế."""
        if self.front_verifier is None or not candidates:
            return []

        boxes = [box for box, _ in candidates]
        compact = self._upper_windows(boxes, (0.65, 0.80), (0.0,))
        compact_scores = self.front_verifier.score_boxes(img, compact)
        screened = [box for i, box in enumerate(boxes) if min(compact_scores[i * 2:i * 2 + 2]) >= 0.98]
        weak_pairs = [box for box, support in candidates if box[4] < _CONTEXT_REVIEW_MIN_CONF and support >= 0.42]

        # Hai vùng ngữ cảnh phải đồng ý với bộ xác thực phần lõi.
        scales, shifts = (1.2, 1.4), (-0.18, 0.0, 0.18)
        threshold = max(0.50, self.prob_thresh)
        expanded = self._upper_windows(screened, scales, shifts)
        scores = self._score_boxes(img, expanded, neutral_position=True, normalize_core=True) if expanded else []
        windows_per_box = len(scales) * len(shifts)
        confirmed = []
        for i, box in enumerate(screened):
            start = i * windows_per_box
            if sum(score >= threshold for score in scores[start:start + windows_per_box]) >= 2:
                confirmed.append(box)

        weak = [box for box in weak_pairs if box in screened and box not in confirmed]
        if weak:
            # Khung yếu chưa được chấm lại ở lượt chuẩn cần đồng thuận mạnh của
            # YOLO hai chiều và có điểm đầu người ở cả khung gốc lẫn vùng cắt nhỏ.
            original_scores = self.front_verifier.score_boxes(img, weak)
            small = self._upper_windows(weak, (0.65,), shifts)
            small_scores = self._score_boxes(img, small, neutral_position=True, normalize_core=True)
            confirmed.extend(box for i, (box, score) in enumerate(zip(weak, original_scores))
                             if score >= 0.90 and max(small_scores[i * len(shifts):(i + 1) * len(shifts)]) >= self.prob_thresh)
        # Chấm thêm trên ảnh lật chỉ khi hai khung trùng nhau phần lớn diện tích.
        unresolved = [box for box, support in candidates
                      if box[4] < _CONTEXT_REVIEW_MIN_CONF and support >= 0.75 and box not in confirmed]
        if unresolved:
            confirmed.extend(self._review_mirrored_upper_heads(img, unresolved, threshold))
        return confirmed

    def recover_edge_heads(self, img: np.ndarray, candidates: list, detector_threshold: float = 0.20) -> list:
        """Xác thực cùng một vùng cắt ở hai hướng cho các khung đủ điều kiện ghế biên."""
        if self.front_verifier is None or not candidates:
            return []

        mirror = cv2.flip(img, 1)
        width = img.shape[1]
        recovered = []
        shifts = (-0.18, 0, 0.18)
        for box, support, direction in candidates:
            below_detector_threshold = box[4] < detector_threshold
            windows = []
            if not below_detector_threshold:
                windows = self._upper_windows([box], (0.65, 1.0), shifts, -0.12)
                windows.extend(self._upper_windows([box], (0.65,), shifts))
            standard_window_count = len(windows)
            min_focus_overlap = 0.65 if below_detector_threshold else 0.70
            if support >= min_focus_overlap and direction:
                # Một khung rộng có thể bao cả vai. Chấm các vùng nhỏ nằm cao hơn
                # và lệch về phía biên ghế để tránh lấy nhầm đầu người ở ghế bên cạnh.
                windows.extend(self._upper_windows([box], (0.35, 0.40, 0.45), (0.45 * direction,), -0.30))
            if not windows:
                continue
            reflected = [(width - x2, y1, width - x1, y2, c) for x1, y1, x2, y2, c in windows]
            scores = self._score_boxes(img, windows, neutral_position=True, normalize_core=True)
            mirror_scores = self._score_boxes(mirror, reflected, neutral_position=True, normalize_core=True)

            # Bộ xác thực ngữ cảnh phải đồng ý trên cùng vùng trước khi chấm lại bằng bộ lọc 2 kênh.
            supported = [(i, min(score, other)) for i, (score, other) in enumerate(zip(scores, mirror_scores))
                         if min(score, other) >= 0.15]
            if not supported:
                continue
            compact = [windows[i] for i, _ in supported]
            reflected_compact = [reflected[i] for i, _ in supported]
            legacy = self.front_verifier.score_boxes(img, compact)
            mirrored_legacy = self.front_verifier.score_boxes(mirror, reflected_compact)
            verified = [(i, score) for (i, score), first, second in zip(supported, legacy, mirrored_legacy)
                        if min(first, second) >= 0.98]
            focused_threshold = max(0.90 if below_detector_threshold else 0.50, self.prob_thresh)
            if sum(i >= standard_window_count and score >= focused_threshold for i, score in verified) >= 2:
                recovered.append(box)
                continue
            votes = [score for i, score in verified if i < standard_window_count]
            if not votes:
                continue

            best = max(votes)
            strong_context = best >= max(0.50, self.prob_thresh)
            if support >= 0.42:
                if strong_context or (support >= 0.75 and best >= self.prob_thresh and len(votes) >= 2):
                    recovered.append(box)
            elif strong_context and box[4] >= 0.40:
                # Chỉ một lượt YOLO thấy khung rõ: cần cả hai bộ lọc đồng ý thêm trên khung gốc.
                if (self.score_boxes(img, [box], neutral_position=True)[0] >= self.prob_thresh
                        and self.front_verifier.score_boxes(img, [box])[0] >= 0.95):
                    recovered.append(box)
        return recovered

    def review_group_head_contexts(self, img: np.ndarray, boxes: list) -> list:
        """Check upper head crops for candidates already seen at two resolutions."""
        if not boxes:
            return []
        scales, shifts = (0.65, 0.80, 1.0, 1.2), (-0.18, 0, 0.18)
        windows = self._upper_windows(boxes, scales, shifts)
        width = img.shape[1]
        mirror = cv2.flip(img, 1)
        reflected = [(width - x2, y1, width - x1, y2, c) for x1, y1, x2, y2, c in windows]
        direct = self._score_boxes(img, windows, neutral_position=True, normalize_core=True)
        mirrored = self._score_boxes(mirror, reflected, neutral_position=True, normalize_core=True)
        threshold = max(0.45, self.prob_thresh)
        promising = [i for i, (a, b) in enumerate(zip(direct, mirrored)) if min(a, b) >= threshold]
        if not promising:
            return []
        legacy = self.front_verifier.score_boxes(img, [windows[i] for i in promising])
        mirror_legacy = self.front_verifier.score_boxes(mirror, [reflected[i] for i in promising])
        votes = [0] * len(boxes)
        windows_per_box = len(scales) * len(shifts)
        for i, a, b in zip(promising, legacy, mirror_legacy):
            if min(a, b) >= 0.98:
                votes[i // windows_per_box] += 1
        return [box for box, count in zip(boxes, votes) if count >= 2]

    def filter_head_boxes(self, img: np.ndarray, head_boxes: list, prob_thresh: float = None) -> list:
        """
        Lọc các khung ứng viên đầu người từ Tầng 1:
        - Các khung rõ nét độ tự tin rất cao (conf >= high_conf_bypass) được giữ thẳng.
        - Khung có điểm YOLO đủ mạnh được chấm lại với vị trí trung hòa, vùng lõi đầu/vai và nhiều kích thước vùng cắt.
        """
        if self.model is None or img is None or not head_boxes:
            return list(head_boxes)
        thresh = self.prob_thresh if prob_thresh is None else prob_thresh
        probs = self.score_boxes(img, head_boxes)
        keep = [float(box[4]) >= self.high_conf_bypass or prob >= thresh
                for box, prob in zip(head_boxes, probs)]
        shifted_review = []
        review_threshold = max(0.50, thresh)
        if self.in_channels == 4:
            review = [i for i, box in enumerate(head_boxes)
                      if not keep[i] and float(box[4]) >= _CONTEXT_REVIEW_MIN_CONF]
            for options in ({"neutral_position": True}, {"normalize_core": True}):
                if not review:
                    break
                review_probs = self._score_boxes(img, [head_boxes[i] for i in review], **options)
                for i, prob in zip(review, review_probs):
                    keep[i] = prob >= review_threshold
                    if (options.get("neutral_position") and thresh <= prob < review_threshold
                            and probs[i] >= 0.75 * thresh):
                        shifted_review.append(i)
                review = [i for i in review if not keep[i]]
            if review:
                verified = self._review_at_different_scales(img, [head_boxes[i] for i in review], review_threshold)
                for i, accepted in zip(review, verified):
                    keep[i] = accepted
                review = [i for i in review if not keep[i]]
            if review:
                verified = self._review_upper_part(img, [head_boxes[i] for i in review], review_threshold)
                for i, accepted in zip(review, verified):
                    keep[i] = accepted
        rejected = [box for box, accepted in zip(head_boxes, keep) if not accepted and box[4] >= 0.50]
        recovered = self.recover_front_heads(img, rejected) if rejected else []
        shifted_review = [i for i in shifted_review if not keep[i] and head_boxes[i] not in recovered]
        if shifted_review:
            boxes = [head_boxes[i] for i in shifted_review]
            verified = self._review_shifted_context(img, boxes, review_threshold)
            for i, accepted in zip(shifted_review, verified):
                keep[i] = accepted
        return [box for box, accepted in zip(head_boxes, keep) if accepted or box in recovered]
