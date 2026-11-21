import os
import cv2
import numpy as np
import torch
import torch.nn as nn


def extract_context_tensor(gray_img: np.ndarray, x1: float, y1: float, x2: float, y2: float, out_size: int = 64) -> np.ndarray:
    """
    Trích xuất tensor ngữ cảnh 2 kênh (2, out_size, out_size) quanh khung ứng viên (x1, y1, x2, y2):
    - Kênh 0: Vùng ảnh xám mở rộng (rộng thêm 55% mỗi bên, cao thêm 35% phía trên tựa ghế
      và 115% phía dưới để nhìn rõ cổ, vai, thân người hoặc mặt đệm ghế trống).
    - Kênh 1: Mặt nạ nhị phân đánh dấu đúng vùng khung ứng viên bên trong ngữ cảnh mở rộng,
      giúp mạng phân biệt rõ đâu là đầu người ngồi phía trên balo để trên đùi vs balo nằm độc lập.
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

    # Pad biên bằng màu xám trung bình nếu vượt khỏi mép ảnh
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

    # Kênh 1: Mặt nạ khung ứng viên trong hệ tọa độ ngữ cảnh mở rộng
    mask = np.zeros((out_size, out_size), dtype=np.float32)
    mx1 = int(np.clip(round(((x1 - cx1) / crop_w) * out_size), 0, out_size - 1))
    mx2 = int(np.clip(round(((x2 - cx1) / crop_w) * out_size), mx1 + 1, out_size))
    my1 = int(np.clip(round(((y1 - cy1) / crop_h) * out_size), 0, out_size - 1))
    my2 = int(np.clip(round(((y2 - cy1) / crop_h) * out_size), my1 + 1, out_size))
    mask[my1:my2, mx1:mx2] = 1.0

    return np.stack([ch0, mask], axis=0)


class HeadVsBagNet(nn.Module):
    """Mạng CNN gọn nhẹ (~110K tham số) xác thực Đầu người thật (1) vs Balo/Áo khoác/Mũ bảo hiểm/Nhiễu (0)."""

    def __init__(self):
        super().__init__()
        self.features = nn.Sequential(
            nn.Conv2d(2, 24, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(24),
            nn.ReLU(inplace=True),
            nn.MaxPool2d(2),  # 32x32

            nn.Conv2d(24, 48, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(48),
            nn.ReLU(inplace=True),
            nn.MaxPool2d(2),  # 16x16

            nn.Conv2d(48, 96, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(96),
            nn.ReLU(inplace=True),
            nn.MaxPool2d(2),  # 8x8

            nn.Conv2d(96, 128, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(128),
            nn.ReLU(inplace=True),
            nn.AdaptiveAvgPool2d((2, 2)),  # 2x2 giữ thông tin ngữ cảnh trên/dưới (tựa ghế vs vai/thân)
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


class HeadVsBagVerifier:
    """Bộ xác thực Tầng 2 (Stage 2 Context Verifier) chạy batch trên CPU (< 15ms/ảnh)."""

    def __init__(self, weights_path: str = None, prob_thresh: float = 0.28, high_conf_bypass: float = 0.84):
        if weights_path is None:
            weights_path = os.path.join(os.path.dirname(__file__), "models", "head_vs_bag_verifier.pt")
        self.weights_path = weights_path
        self.prob_thresh = prob_thresh
        self.high_conf_bypass = high_conf_bypass
        self.model = None
        if os.path.isfile(self.weights_path):
            try:
                net = HeadVsBagNet()
                state = torch.load(self.weights_path, map_location="cpu", weights_only=True)
                net.load_state_dict(state)
                net.eval()
                self.model = net
                print(f"[OK] Đã tải bộ xác thực ngữ cảnh Đầu người vs Balo: {self.weights_path}")
            except Exception as e:
                print(f"[CẢNH BÁO] Không tải được HeadVsBagVerifier ({self.weights_path}): {e}")
                self.model = None

    @torch.no_grad()
    def score_boxes(self, img: np.ndarray, head_boxes: list) -> list:
        """Trả về xác suất P(real_human_head) cho từng box (x1, y1, x2, y2, conf)."""
        if self.model is None or img is None or not head_boxes:
            return [1.0] * len(head_boxes)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
        tensors = [extract_context_tensor(gray, x1, y1, x2, y2) for x1, y1, x2, y2, _ in head_boxes]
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
