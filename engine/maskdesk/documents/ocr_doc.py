from __future__ import annotations

import gc
import importlib.util
import io
import os
import re
import threading
import unicodedata
from collections import OrderedDict
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from maskdesk.models import ImageMaskStyle, ManualRedactionBox, RiskWarning, WarningSeverity

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
MAX_OCR_SIDE = 1600

_OCR_LOCK = threading.Lock()
# DirectML (DmlExecutionProvider) uses a single DX12 command allocator per InferenceSession and
# segfaults (0xC0000005) if two threads call session.run() concurrently. Guard inference + teardown!
_OCR_INFER_LOCK = threading.Lock()
_OCR_ENGINE = None
_OCR_BACKEND: Optional[str] = None  # "directml" | "cpu"
_OCR_DML_FAILED: bool = False
_OCR_INIT_ERROR: Optional[str] = None

# Bounded LRU cache for image OCR boxes keyed by (resolved_path, mtime_ns, size)
# so Step 3 (apply_image_mask) reuses Step 1 scan boxes in ~20ms instead of re-OCR'ing!
_IMAGE_BOX_CACHE_LOCK = threading.Lock()
_IMAGE_BOX_CACHE: "OrderedDict[Tuple[str, int, int], List[Tuple[List[List[float]], str, float]]]" = OrderedDict()
_IMAGE_BOX_CACHE_MAX = 32


def _has_directml_provider() -> bool:
    if _OCR_DML_FAILED:
        return False
    try:
        import onnxruntime as ort

        return "DmlExecutionProvider" in ort.get_available_providers()
    except Exception:
        return False


def _create_cpu_ocr():
    from rapidocr_onnxruntime import RapidOCR

    # Measured CPU optimum: rec_batch_num=1 avoids padding + L2 cache thrashing (~4.1x faster than default!)
    threads = min(8, max(2, (os.cpu_count() or 4) // 2))
    return RapidOCR(
        det_limit_side_len=736,
        intra_op_num_threads=threads,
        inter_op_num_threads=1,
        rec_batch_num=1,
        use_cls=False,
    )


def _create_dml_ocr():
    from rapidocr_onnxruntime import RapidOCR

    # Measured DirectML GPU/iGPU optimum: rec_batch_num=6 saturates DX12 shaders (~11.4x faster than baseline!)
    return RapidOCR(
        use_dml=True,
        det_use_dml=True,
        rec_use_dml=True,
        det_limit_side_len=736,
        rec_batch_num=6,
        use_cls=False,
    )


def get_ocr_engine():
    """Lazy-load hardware-adaptive RapidOCR (DirectML iGPU/dGPU first, automatic CPU tuned fallback)."""
    global _OCR_ENGINE, _OCR_BACKEND, _OCR_DML_FAILED, _OCR_INIT_ERROR
    with _OCR_LOCK:
        if _OCR_ENGINE is not None:
            return _OCR_ENGINE
        if _OCR_INIT_ERROR is not None:
            return None

        if _has_directml_provider():
            try:
                _OCR_ENGINE = _create_dml_ocr()
                _OCR_BACKEND = "directml"
                return _OCR_ENGINE
            except Exception:
                _OCR_DML_FAILED = True

        try:
            _OCR_ENGINE = _create_cpu_ocr()
            _OCR_BACKEND = "cpu"
            return _OCR_ENGINE
        except Exception as exc:
            _OCR_INIT_ERROR = str(exc)
            return None


def _fallback_to_cpu_ocr():
    """Tear down a failing DirectML session (e.g. old GPU driver TDR) and switch transparently to CPU."""
    global _OCR_ENGINE, _OCR_BACKEND, _OCR_DML_FAILED, _OCR_INIT_ERROR
    with _OCR_LOCK:
        _OCR_DML_FAILED = True
        _OCR_ENGINE = None
        _OCR_BACKEND = None
        try:
            _OCR_ENGINE = _create_cpu_ocr()
            _OCR_BACKEND = "cpu"
            return _OCR_ENGINE
        except Exception as exc:
            _OCR_INIT_ERROR = str(exc)
            return None


def clear_image_ocr_cache() -> None:
    with _IMAGE_BOX_CACHE_LOCK:
        _IMAGE_BOX_CACHE.clear()


def release_ocr_memory() -> None:
    """Unload RapidOCR ONNX sessions & cached boxes to return RAM/VRAM immediately."""
    global _OCR_ENGINE, _OCR_BACKEND
    with _OCR_INFER_LOCK:
        with _OCR_LOCK:
            _OCR_ENGINE = None
            _OCR_BACKEND = None
    clear_image_ocr_cache()
    gc.collect()


def is_ocr_available() -> Tuple[bool, str]:
    """Zero-memory availability check (never eagerly loads ONNX models on /api/health!)."""
    if _OCR_ENGINE is not None:
        if _OCR_BACKEND == "directml":
            return True, "RapidOCR 离线 OCR 已就绪（DirectML 核显/独显加速）"
        return True, "RapidOCR 离线 OCR 已就绪（CPU 多核极速模式）"
    if _OCR_INIT_ERROR is not None:
        return False, f"RapidOCR 未就绪：{_OCR_INIT_ERROR}"
    if importlib.util.find_spec("rapidocr_onnxruntime") is not None:
        return True, "RapidOCR 离线 OCR 可用（按需懒加载 · 支持 DirectML 核显加速）"
    return False, "RapidOCR 未就绪：未安装 rapidocr-onnxruntime"


def _is_nearly_blank(arr: np.ndarray) -> bool:
    """1ms fast-skip check for solid white/blank scanned separator pages."""
    if arr is None or arr.size == 0:
        return True
    sample = arr[::8, ::8]
    if sample.size == 0:
        return True
    return float(np.std(sample)) < 2.5


def _visual_width(text: str) -> float:
    """Compute approximate visual horizontal width (CJK/Fullwidth=2.0, ASCII/halfwidth=1.0)."""
    total = 0.0
    for ch in text:
        eaw = unicodedata.east_asian_width(ch)
        total += 2.0 if eaw in ("W", "F") else 1.0
    return total


def _load_bounded_rgb_array(image_source) -> Tuple[np.ndarray, float]:
    """Load an image path/bytes/ndarray and downscale if larger than MAX_OCR_SIDE."""
    if isinstance(image_source, np.ndarray):
        arr = image_source
        if arr.ndim == 2:
            arr = np.stack([arr, arr, arr], axis=-1)
        elif arr.ndim == 3 and arr.shape[2] == 4:
            arr = arr[:, :, :3]
        h, w = arr.shape[:2]
        max_dim = max(w, h)
        if max_dim > MAX_OCR_SIDE:
            scale = MAX_OCR_SIDE / float(max_dim)
            pil = Image.fromarray(arr).resize(
                (max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.BILINEAR
            )
            out = np.asarray(pil)
            pil.close()
            return out, scale
        return arr, 1.0

    if isinstance(image_source, (bytes, bytearray)):
        img = Image.open(io.BytesIO(image_source)).convert("RGB")
    elif isinstance(image_source, (str, Path)):
        img = Image.open(image_source).convert("RGB")
    elif isinstance(image_source, Image.Image):
        img = image_source.convert("RGB")
    else:
        return image_source, 1.0

    w, h = img.size
    scale = 1.0
    max_dim = max(w, h)
    if max_dim > MAX_OCR_SIDE:
        scale = MAX_OCR_SIDE / float(max_dim)
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.BILINEAR)
    arr = np.asarray(img)
    img.close()
    return arr, scale


def _image_cache_key(image_source) -> Optional[Tuple[str, int, int]]:
    if not isinstance(image_source, (str, Path)):
        return None
    try:
        p = Path(image_source)
        st = p.stat()
        return (str(p.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def ocr_image_boxes(image_source) -> List[Tuple[List[List[float]], str, float]]:
    """Run RapidOCR on a file path, bytes, PIL image, or ndarray; cache file boxes & auto-fallback DML->CPU."""
    cache_key = _image_cache_key(image_source)
    if cache_key is not None:
        with _IMAGE_BOX_CACHE_LOCK:
            cached = _IMAGE_BOX_CACHE.get(cache_key)
            if cached is not None:
                _IMAGE_BOX_CACHE.move_to_end(cache_key)
                return cached

    arr, scale = _load_bounded_rgb_array(image_source)
    if _is_nearly_blank(arr):
        del arr
        return []

    with _OCR_INFER_LOCK:
        eng = get_ocr_engine()
        if eng is None:
            del arr
            return []

        try:
            result, _ = eng(arr, use_cls=False)
        except Exception:
            if _OCR_BACKEND == "directml":
                cpu_eng = _fallback_to_cpu_ocr()
                if cpu_eng is None:
                    del arr
                    return []
                result, _ = cpu_eng(arr, use_cls=False)
            else:
                del arr
                raise
    del arr

    if not result:
        out: List[Tuple[List[List[float]], str, float]] = []
    else:
        inv = 1.0 / scale if scale > 0 else 1.0
        out = []
        for item in result:
            if len(item) >= 3 and item[1]:
                poly = [[pt[0] * inv, pt[1] * inv] for pt in item[0]]
                out.append((poly, str(item[1]), float(item[2])))

    if cache_key is not None:
        with _IMAGE_BOX_CACHE_LOCK:
            _IMAGE_BOX_CACHE[cache_key] = out
            _IMAGE_BOX_CACHE.move_to_end(cache_key)
            while len(_IMAGE_BOX_CACHE) > _IMAGE_BOX_CACHE_MAX:
                _IMAGE_BOX_CACHE.popitem(last=False)
    return out


def ocr_extract_text(image_source) -> str:
    boxes = ocr_image_boxes(image_source)
    return "\n".join(text for _, text, _ in boxes)


def scan_image(path: Path) -> Tuple[str, List[RiskWarning]]:
    """Extract text from a screenshot/photo using offline RapidOCR."""
    avail, msg = is_ocr_available()
    if not avail:
        return "", [
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="OCR_UNAVAILABLE",
                location=path.name,
                message=msg,
            )
        ]

    text = ocr_extract_text(str(path))
    warnings: List[RiskWarning] = []
    if not text.strip():
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.MEDIUM,
                code="IMAGE_NO_TEXT",
                location=path.name,
                message="图片未识别到清晰文字，请人工确认是否存在手写/印章敏感信息。",
            )
        )
    else:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.INFO,
                code="IMAGE_OCR_APPLIED",
                location=path.name,
                message="已通过本地离线 RapidOCR 提取图片文字，脱敏将在原图对应坐标执行像素级覆盖打码。",
            )
        )
    return text, warnings


def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    ]
    for fp in candidates:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size=max(11, size))
            except Exception:
                continue
    return ImageFont.load_default()


def _apply_mosaic(img: Image.Image, box: Tuple[int, int, int, int]) -> None:
    x1, y1, x2, y2 = box
    w, h = max(1, x2 - x1), max(1, y2 - y1)
    region = img.crop((x1, y1, x2, y2))
    block = max(6, min(w, h) // 3)
    small_w = max(1, w // block)
    small_h = max(1, h // block)
    pixelated = region.resize((small_w, small_h), Image.Resampling.BILINEAR).resize(
        (w, h), Image.Resampling.NEAREST
    )
    img.paste(pixelated, (x1, y1))


def redact_pil_image(
    img: Image.Image,
    boxes: Sequence[Tuple[List[List[float]], str, float]],
    pairs: Sequence[Tuple[str, str]],
    style: ImageMaskStyle = ImageMaskStyle.MOSAIC,
) -> int:
    """Redact sensitive spans in-place on an RGB PIL image using OCR boxes; return redacted span count."""
    ordered = sorted(
        [(src, dst) for src, dst in pairs if src],
        key=lambda kv: len(kv[0]),
        reverse=True,
    )
    if not ordered or not boxes:
        return 0

    lookup = dict(ordered)
    pattern = re.compile("|".join(re.escape(src) for src, _ in ordered))
    draw = ImageDraw.Draw(img)
    img_w, img_h = img.size
    redacted_count = 0

    for poly, line_text, _ in boxes:
        matches = list(pattern.finditer(line_text))
        if not matches:
            continue
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        lx1, ly1, lx2, ly2 = min(xs), min(ys), max(xs), max(ys)
        line_w = max(1.0, lx2 - lx1)
        total_vis_w = max(1.0, _visual_width(line_text))

        for m in matches:
            redacted_count += 1
            frac_s = _visual_width(line_text[: m.start()]) / total_vis_w
            frac_e = _visual_width(line_text[: m.end()]) / total_vis_w
            pad_x = max(8, int((ly2 - ly1) * 0.25))
            pad_y = 4
            bx1 = max(0, int(lx1 + line_w * frac_s) - pad_x)
            bx2 = min(img_w, int(lx1 + line_w * frac_e) + pad_x)
            by1 = max(0, int(ly1) - pad_y)
            by2 = min(img_h, int(ly2) + pad_y)
            if bx2 <= bx1 or by2 <= by1:
                continue

            if style == ImageMaskStyle.MOSAIC:
                _apply_mosaic(img, (bx1, by1, bx2, by2))
            elif style == ImageMaskStyle.BLACK:
                draw.rectangle((bx1, by1, bx2, by2), fill=(18, 22, 26))
            else:
                replacement = lookup[m.group(0)]
                box_w = max(12, bx2 - bx1)
                box_h = max(12, by2 - by1)
                # Auto-fit font size so replacement token stays crisp and never overflows narrow boxes
                vis_w = max(1.0, _visual_width(replacement))
                fit_sz = min(int(box_h * 0.68), int((box_w - 6) / max(1.0, vis_w * 0.56)))
                if fit_sz < 10:
                    m_tok = re.match(r"^\[([一-鿿A-Za-z]{1,4})_0*(\d+)(?:_.*)?\]$", replacement.strip())
                    if m_tok:
                        replacement = f"[{m_tok.group(1)[0]}{m_tok.group(2)}]"
                        vis_w = max(1.0, _visual_width(replacement))
                        fit_sz = min(int(box_h * 0.68), int((box_w - 4) / max(1.0, vis_w * 0.56)))
                font_sz = max(9, min(28, fit_sz))
                draw.rectangle(
                    (bx1, by1, bx2, by2),
                    fill=(255, 255, 255),
                    outline=(15, 118, 110),
                    width=2,
                )
                font = _load_cjk_font(font_sz)
                draw.text((bx1 + 3, by1 + max(1, (box_h - font_sz) // 3)), replacement, fill=(15, 118, 110), font=font)

    return redacted_count


def apply_manual_boxes_to_pil(
    img: Image.Image,
    manual_boxes: Sequence[ManualRedactionBox],
    style: ImageMaskStyle = ImageMaskStyle.BLACK,
) -> int:
    """Destructively redact user-drawn normalized [0..1] stamp/signature boxes on an RGB PIL image."""
    if not manual_boxes:
        return 0
    draw = ImageDraw.Draw(img)
    w, h = img.size
    applied = 0
    for mb in manual_boxes:
        nx1, nx2 = sorted((max(0.0, min(1.0, mb.x1)), max(0.0, min(1.0, mb.x2))))
        ny1, ny2 = sorted((max(0.0, min(1.0, mb.y1)), max(0.0, min(1.0, mb.y2))))
        bx1, by1, bx2, by2 = int(nx1 * w), int(ny1 * h), int(nx2 * w), int(ny2 * h)
        if bx2 - bx1 < 4 or by2 - by1 < 4:
            continue
        applied += 1
        if style == ImageMaskStyle.MOSAIC:
            _apply_mosaic(img, (bx1, by1, bx2, by2))
        elif style == ImageMaskStyle.TOKEN_BOX:
            draw.rectangle((bx1, by1, bx2, by2), fill=(255, 255, 255), outline=(185, 28, 28), width=2)
            label = f"[{mb.label or '已遮挡'}]"
            bw, bh = bx2 - bx1, by2 - by1
            fsz = max(10, min(24, int(min(bh * 0.45, bw / max(2.0, _visual_width(label) * 0.65)))))
            font = _load_cjk_font(fsz)
            draw.text((bx1 + 6, by1 + max(4, (bh - fsz) // 2)), label, fill=(185, 28, 28), font=font)
        else:
            draw.rectangle((bx1, by1, bx2, by2), fill=(18, 22, 26))
    return applied


def apply_image_mask(
    input_path: Path,
    output_path: Path,
    pairs: Sequence[Tuple[str, str]],
    style: ImageMaskStyle = ImageMaskStyle.TOKEN_BOX,
    manual_boxes: Optional[Sequence[ManualRedactionBox]] = None,
) -> Tuple[int, List[RiskWarning]]:
    """Redact sensitive text regions and manual stamp/signature boxes on image pixels & strip EXIF."""
    avail, msg = is_ocr_available()
    if not avail:
        raise ValueError(msg)

    boxes = ocr_image_boxes(str(input_path))
    img = Image.open(input_path).convert("RGB")
    redacted_count = redact_pil_image(img, boxes, pairs, style=style)
    manual_count = apply_manual_boxes_to_pil(img, manual_boxes or [], style=style)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Re-saving converted RGB image naturally strips all EXIF/GPS/Camera metadata
    img.save(output_path)

    extra_msg = f"（含 {manual_count} 处手动红框遮挡）" if manual_count > 0 else ""
    warnings = [
        RiskWarning(
            severity=WarningSeverity.INFO,
            code="IMAGE_PIXEL_REDACTED",
            location=output_path.name,
            message=f"已完成 {redacted_count + manual_count} 处敏感区域像素级打码{extra_msg}并清空 EXIF 元数据。",
        )
    ]
    return redacted_count + manual_count, warnings
