"""Entrena el modelo base de dígitos manuscritos y lo exporta a ONNX.

Uso:
    python -m tools.train_digit_model --out ../models/digits/digits_cnn.onnx
    python -m tools.train_digit_model --extra ../data/dataset_digitos   # afinar con recortes confirmados

El modelo base se entrena con MNIST (dígitos manuscritos de dominio público) con
aumentos de datos que imitan las condiciones de las actas (grosor de trazo,
inclinación, desplazamiento, ruido). Es un modelo BASE: antes de usarlo en
producción debe validarse con recortes reales de actas (ver tools/phase1_diagnostics.py).
Los recortes confirmados en la revisión humana se exportan como dataset etiquetado
(data/dataset_digitos/<digito>/*.png) para reentrenar/afinar con --extra.

Requiere PyTorch (solo para entrenar; la inferencia usa ONNX Runtime).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import struct
import time
import urllib.request
from pathlib import Path

import numpy as np

MNIST_URLS = {
    "train_x": "https://ossci-datasets.s3.amazonaws.com/mnist/train-images-idx3-ubyte.gz",
    "train_y": "https://ossci-datasets.s3.amazonaws.com/mnist/train-labels-idx1-ubyte.gz",
    "test_x": "https://ossci-datasets.s3.amazonaws.com/mnist/t10k-images-idx3-ubyte.gz",
    "test_y": "https://ossci-datasets.s3.amazonaws.com/mnist/t10k-labels-idx1-ubyte.gz",
}


def _download(cache: Path) -> dict[str, np.ndarray]:
    cache.mkdir(parents=True, exist_ok=True)
    out = {}
    for k, url in MNIST_URLS.items():
        f = cache / url.rsplit("/", 1)[1]
        if not f.exists():
            print("descargando", url)
            urllib.request.urlretrieve(url, f)
        with gzip.open(f, "rb") as fh:
            data = fh.read()
        if k.endswith("x"):
            _, n, r, c = struct.unpack(">IIII", data[:16])
            out[k] = np.frombuffer(data, np.uint8, offset=16).reshape(n, r, c)
        else:
            out[k] = np.frombuffer(data, np.uint8, offset=8).astype(np.int64)
    return out


def _load_extra(folder: Path) -> tuple[np.ndarray, np.ndarray]:
    """Carga recortes etiquetados (carpetas 0..9) ya normalizados a 28x28 con el mismo preprocesamiento."""
    import cv2
    xs, ys = [], []
    for d in range(10):
        for p in sorted((folder / str(d)).glob("*.png")):
            im = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
            if im is None or im.shape != (28, 28):
                continue
            xs.append(im)
            ys.append(d)
    if not xs:
        return np.zeros((0, 28, 28), np.uint8), np.zeros((0,), np.int64)
    return np.stack(xs), np.array(ys, np.int64)


def main() -> None:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F

    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[2] / "models" / "digits" / "digits_cnn.onnx"))
    ap.add_argument("--cache", default=str(Path(__file__).resolve().parents[2] / "data" / "cache" / "mnist"))
    ap.add_argument("--extra", default=None, help="carpeta con recortes etiquetados 0..9 (28x28)")
    ap.add_argument("--epochs", type=int, default=6)
    ap.add_argument("--seed", type=int, default=2027)
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    torch.set_num_threads(max(1, torch.get_num_threads()))

    d = _download(Path(args.cache))
    xtr, ytr = d["train_x"], d["train_y"]
    if args.extra:
        ex, ey = _load_extra(Path(args.extra))
        print("recortes reales adicionales:", len(ex))
        if len(ex):
            rep = max(1, 6000 // max(1, len(ex)))  # sobremuestreo del dominio real
            xtr = np.concatenate([xtr] + [ex] * rep)
            ytr = np.concatenate([ytr] + [ey] * rep)

    class Net(nn.Module):
        def __init__(self):
            super().__init__()
            self.c1 = nn.Conv2d(1, 32, 3, padding=1)
            self.b1 = nn.BatchNorm2d(32)
            self.c2 = nn.Conv2d(32, 32, 3, padding=1)
            self.b2 = nn.BatchNorm2d(32)
            self.c3 = nn.Conv2d(32, 64, 3, padding=1)
            self.b3 = nn.BatchNorm2d(64)
            self.c4 = nn.Conv2d(64, 64, 3, padding=1)
            self.b4 = nn.BatchNorm2d(64)
            self.fc1 = nn.Linear(64 * 7 * 7, 128)
            self.drop = nn.Dropout(0.3)
            self.fc2 = nn.Linear(128, 10)

        def forward(self, x):
            x = F.relu(self.b1(self.c1(x)))
            x = F.max_pool2d(F.relu(self.b2(self.c2(x))), 2)
            x = F.relu(self.b3(self.c3(x)))
            x = F.max_pool2d(F.relu(self.b4(self.c4(x))), 2)
            x = self.drop(F.relu(self.fc1(x.flatten(1))))
            return self.fc2(x)

    net = Net()

    def augment(xb: torch.Tensor) -> torch.Tensor:
        n = xb.shape[0]
        # grosor de trazo variable (bolígrafo fino / marcador)
        k = np.random.choice([0, 1, 2], p=[0.5, 0.3, 0.2])
        if k == 1:
            xb = F.max_pool2d(xb, 3, stride=1, padding=1)
        elif k == 2:
            xb = -F.max_pool2d(-xb, 2, stride=1, padding=0)
            xb = F.pad(xb, (0, 1, 0, 1))
        # rotación, escala, desplazamiento, cizalla
        ang = (torch.rand(n) - 0.5) * 2 * np.deg2rad(12)
        sc = 1 + (torch.rand(n) - 0.5) * 0.25
        sh = (torch.rand(n) - 0.5) * 0.3
        tx = (torch.rand(n) - 0.5) * 0.2
        ty = (torch.rand(n) - 0.5) * 0.2
        cos, sin = torch.cos(ang) / sc, torch.sin(ang) / sc
        theta = torch.stack([torch.stack([cos, -sin + sh, tx], 1), torch.stack([sin, cos, ty], 1)], 1)
        grid = F.affine_grid(theta, xb.shape, align_corners=False)
        xb = F.grid_sample(xb, grid, align_corners=False)
        # ruido y contraste
        xb = xb * (0.7 + 0.3 * torch.rand(n, 1, 1, 1)) + 0.08 * torch.randn_like(xb) * (torch.rand(n, 1, 1, 1) < 0.5)
        return xb.clamp(0, 1)

    X = torch.from_numpy(xtr).float().unsqueeze(1) / 255.0
    Y = torch.from_numpy(ytr)
    Xte = torch.from_numpy(d["test_x"]).float().unsqueeze(1) / 255.0
    Yte = torch.from_numpy(d["test_y"])

    opt = torch.optim.AdamW(net.parameters(), lr=2e-3, weight_decay=1e-4)
    steps = args.epochs * (len(X) // 128)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=3e-3, total_steps=steps)
    t0 = time.time()
    for ep in range(args.epochs):
        net.train()
        perm = torch.randperm(len(X))
        for i in range(0, len(X) - 127, 128):
            idx = perm[i:i + 128]
            xb = augment(X[idx])
            loss = F.cross_entropy(net(xb), Y[idx], label_smoothing=0.05)
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
        net.eval()
        with torch.no_grad():
            acc = (net(Xte).argmax(1) == Yte).float().mean().item()
        print(f"época {ep + 1}/{args.epochs} pérdida={loss.item():.4f} exactitud_test_mnist={acc:.4f} ({time.time() - t0:.0f}s)")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    net.eval()
    dummy = torch.zeros(1, 1, 28, 28)
    torch.onnx.export(net, dummy, str(out), input_names=["input"], output_names=["logits"],
                      dynamic_axes={"input": {0: "n"}, "logits": {0: "n"}}, opset_version=17, dynamo=False)
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    card = {
        "modelo": out.name,
        "sha256": sha,
        "entrada": "1x28x28 float32, fondo 0, trazo 1, dígito centrado por centro de masa en caja 20x20 (formato MNIST)",
        "salida": "logits de 10 clases (0-9); aplicar softmax",
        "entrenamiento": "MNIST + aumentos" + (f" + recortes reales de {args.extra}" if args.extra else ""),
        "exactitud_test_mnist": round(acc, 4),
        "epocas": args.epochs,
        "semilla": args.seed,
        "fecha": time.strftime("%Y-%m-%d %H:%M:%S"),
        "estado_validacion": "BASE - pendiente de validación con actas reales (tools/phase1_diagnostics.py)",
    }
    out.with_suffix(".json").write_text(json.dumps(card, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(card, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
