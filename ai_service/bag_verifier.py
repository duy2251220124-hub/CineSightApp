import os
import cv2
import numpy as np
import torch
import torch.nn as nn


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


def extract_structural_context_tensor(gray_img: np.ndarray, x1: float, y1: float, x2: float, y2: float, out_size: int = 64) -> np.ndarray:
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

    # Kênh 0: Local Z-score normalized luminance nén vào [-1, 1] rồi dịch về [0, 1]
    mean_val = float(crop_f.mean())
    std_val = float(crop_f.std())
    ch0_z = 0.5 * (np.tanh((crop_f - mean_val) / (std_val + 10.0)) + 1.0)

    # Kênh 1: Sobel Gradient Magnitude chuẩn hóa cục bộ (bắt hình dáng vòm đầu & hai vai)
    gx = cv2.Sobel(crop_f, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(crop_f, cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.magnitude(gx, gy)
    g_scale = float(np.percentile(grad, 95)) + 12.0
    ch1_edge = np.clip(grad / g_scale, 0.0, 1.0)

    # Kênh 2: Candidate Box Mask
    mask = np.zeros((out_size, out_size), dtype=np.float32)
    mx1 = int(np.clip(round(((x1 - cx1) / crop_w) * out_size), 0, out_size - 1))
    mx2 = int(np.clip(round(((x2 - cx1) / crop_w) * out_size), mx1 + 1, out_size))
    my1 = int(np.clip(round(((y1 - cy1) / crop_h) * out_size), 0, out_size - 1))
    my2 = int(np.clip(round(((y2 - cy1) / crop_h) * out_size), my1 + 1, out_size))
    mask[my1:my2, mx1:mx2] = 1.0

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

    def __init__(self, weights_path: str = None, prob_thresh: float = 0.215, high_conf_bypass: float = 0.71):
        if weights_path is None:
            v3_default = os.path.join(os.path.dirname(__file__), "models", "head_vs_bag_verifier_v3.pt")
            legacy_default = os.path.join(os.path.dirname(__file__), "models", "head_vs_bag_verifier.pt")
            weights_path = v3_default if os.path.isfile(v3_default) else legacy_default
        self.weights_path = weights_path
        self.prob_thresh = prob_thresh
        self.high_conf_bypass = high_conf_bypass
        self.model = None
        self.in_channels = 2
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

    @torch.no_grad()
    def score_boxes(self, img: np.ndarray, head_boxes: list) -> list:
        """Trả về xác suất P(real_human_head) cho từng box (x1, y1, x2, y2, conf)."""
        if self.model is None or img is None or not head_boxes:
            return [1.0] * len(head_boxes)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
        extractor = extract_structural_context_tensor if self.in_channels == 4 else extract_context_tensor
        tensors = [extractor(gray, x1, y1, x2, y2) for x1, y1, x2, y2, _ in head_boxes]
        batch = torch.from_numpy(np.stack(tensors, axis=0))
        logits = self.model(batch)
        probs = torch.sigmoid(logits).cpu().numpy()
        if probs.ndim == 0:
            return [float(probs.item())]
        return [float(p) for p in probs]

    def filter_head_boxes(self, img: np.ndarray, head_boxes: list, prob_thresh: float = None) -> list:
        """
        Lọc các khung ứng viên đầu người từ Tầng 1:
        - Các khung rõ nét độ tự tin rất cao (conf >= high_conf_bypass) được giữ thẳng.
        - Các khung còn lại được mạng CNN ngữ cảnh xác thực; chỉ loại nếu P(human) < prob_thresh.
        """
        if self.model is None or img is None or not head_boxes:
            return list(head_boxes)
        thresh = self.prob_thresh if prob_thresh is None else prob_thresh
        probs = self.score_boxes(img, head_boxes)
        kept = []
        for box, prob in zip(head_boxes, probs):
            conf = float(box[4])
            if conf >= self.high_conf_bypass or prob >= thresh:
                kept.append(box)
        return kept
