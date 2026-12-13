"""Build standalone Windows MaskDesk Python engine sidecar and stage Tauri bundle resources."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


def main() -> None:
    if sys.platform == "win32":
        import onnxruntime as ort

        provs = ort.get_available_providers()
        if "DmlExecutionProvider" not in provs:
            raise RuntimeError(
                f"Expected onnxruntime-directml (DmlExecutionProvider) for Windows build, got: {provs}"
            )
        print(f"[ok] Verified DirectML GPU/iGPU provider: {provs}")

    repo_root = Path(__file__).resolve().parents[2]
    engine_dir = repo_root / "engine"
    tauri_resources = repo_root / "app" / "src-tauri" / "resources"
    dist_dir = engine_dir / "dist"
    build_dir = engine_dir / "build"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        "maskdesk-engine",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir),
        "--specpath",
        str(build_dir),
        # Hidden imports needed by uvicorn/fastapi/cryptography/onnxruntime
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.protocols.http.h11_impl",
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "uvicorn.lifespan.off",
        "--hidden-import",
        "maskdesk.mcp_stdio",
        "--exclude-module",
        "onnx",
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "pygments",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "scipy",
        "--exclude-module",
        "onnxruntime.transformers",
        "--exclude-module",
        "onnxruntime.quantization",
        "--collect-all",
        "onnxruntime",
        "--collect-all",
        "tokenizers",
        "--collect-all",
        "docx",
        "--collect-all",
        "pptx",
        "--collect-all",
        "pymupdf",
        "--collect-all",
        "rapidocr_onnxruntime",
        str(engine_dir / "sidecar_main.py"),
    ]

    print("Running PyInstaller:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=str(engine_dir))

    # Stage sidecar & INT8 ONNX NER model into app/src-tauri/resources/
    sidecar_src = dist_dir / "maskdesk-engine"
    # Prune unused video codec DLLs (opencv_videoio_ffmpeg*.dll ~28MB) & onnxruntime transformers bloat
    internal_dir = sidecar_src / "_internal"
    pruned_mb = 0.0
    for pattern in ("cv2/opencv_videoio_ffmpeg*.dll", "onnxruntime/transformers", "onnxruntime/quantization"):
        for target in internal_dir.glob(pattern):
            if target.is_file():
                pruned_mb += target.stat().st_size / 1024 / 1024
                target.unlink(missing_ok=True)
            elif target.is_dir():
                pruned_mb += sum(f.stat().st_size for f in target.rglob("*") if f.is_file()) / 1024 / 1024
                shutil.rmtree(target, ignore_errors=True)
    if pruned_mb > 0:
        print(f"[slim] Pruned {pruned_mb:.1f} MB of unused video codecs & build-only modules")
    sidecar_dst = tauri_resources / "sidecar"
    if sidecar_dst.exists():
        shutil.rmtree(sidecar_dst)
    shutil.copytree(sidecar_src, sidecar_dst)
    print(f"[staged] sidecar -> {sidecar_dst}")

    ner_src = engine_dir / "models" / "ner_onnx"
    ner_dst = tauri_resources / "models" / "ner_onnx"
    if (ner_src / "model.onnx").exists():
        if ner_dst.exists():
            shutil.rmtree(ner_dst)
        shutil.copytree(ner_src, ner_dst)
        print(f"[staged] INT8 ONNX NER -> {ner_dst}")
    else:
        print("[warn] engine/models/ner_onnx/model.onnx not found; skipping NER model staging")

    llama_src = engine_dir / "bin" / "llama"
    llama_dst = tauri_resources / "llama"
    if (llama_src / "llama-server.exe").exists():
        if llama_dst.exists():
            shutil.rmtree(llama_dst)
        shutil.copytree(llama_src, llama_dst)
        print(f"[staged] llama.cpp CPU runtime -> {llama_dst}")
    else:
        print("[warn] engine/bin/llama/llama-server.exe not found; skipping llama.cpp staging")


if __name__ == "__main__":
    main()
