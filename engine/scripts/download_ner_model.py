"""Download Mainland Simplified Chinese CLUENER ONNX model and quantize dynamically to INT8 (~98 MB)."""
from __future__ import annotations

import argparse
import shutil
import tempfile
from pathlib import Path
import httpx

REPO = "protectai/gyr66-bert-base-chinese-finetuned-ner-onnx"
FILES = {
    "model_fp32.onnx": f"https://huggingface.co/{REPO}/resolve/main/model.onnx",
    "tokenizer.json": f"https://huggingface.co/{REPO}/resolve/main/tokenizer.json",
    "config.json": f"https://huggingface.co/{REPO}/resolve/main/config.json",
}


def download_and_quantize_cluener(target_dir: Path, force: bool = False) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    quant_dest = target_dir / "model.onnx"
    meta_marker = target_dir / ".model_source"

    if (
        not force
        and quant_dest.exists()
        and meta_marker.exists()
        and meta_marker.read_text(encoding="utf-8").strip() == REPO
    ):
        print(f"[skip] Simplified CLUENER INT8 already ready: {quant_dest} ({quant_dest.stat().st_size / 1024 / 1024:.1f} MB)")
        return

    fp32_path = target_dir / "model_fp32.onnx"
    with httpx.Client(follow_redirects=True, timeout=300.0) as client:
        for local_name, url in FILES.items():
            dest = target_dir / local_name
            if not force and dest.exists() and dest.stat().st_size > 1024:
                print(f"[cached] {dest}")
                continue
            print(f"[download] {local_name} <- {url}")
            tmp = dest.with_suffix(dest.suffix + ".part")
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                with tmp.open("wb") as f:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 512):
                        f.write(chunk)
            tmp.replace(dest)
            print(f"[done] {dest} ({dest.stat().st_size / 1024 / 1024:.1f} MB)")

    print("[quantize] Running ONNXRuntime INT8 dynamic quantization (QInt8)...")
    from onnxruntime.quantization import QuantType, quantize_dynamic

    # Use an ASCII temp directory so onnx C++ shape inference handles non-ASCII Windows paths cleanly
    with tempfile.TemporaryDirectory(prefix="maskdesk_quant_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        tmp_in = tmp_root / "in.onnx"
        tmp_out = tmp_root / "out_int8.onnx"
        shutil.copy2(fp32_path, tmp_in)
        quantize_dynamic(
            model_input=str(tmp_in),
            model_output=str(tmp_out),
            weight_type=QuantType.QInt8,
        )
        shutil.copy2(tmp_out, quant_dest)

    fp32_path.unlink(missing_ok=True)
    meta_marker.write_text(REPO, encoding="utf-8")
    print(f"[ready] {quant_dest} ({quant_dest.stat().st_size / 1024 / 1024:.1f} MB)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    engine_root = Path(__file__).resolve().parents[1]
    download_and_quantize_cluener(engine_root / "models" / "ner_onnx", force=args.force)
