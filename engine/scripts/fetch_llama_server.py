"""Download and extract minimal Windows Vulkan GPU (+CPU fallback) llama-server.exe + DLLs into engine/bin/llama/."""
from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import httpx

URLS = [
    "https://github.com/ggml-org/llama.cpp/releases/download/b12927/llama-b12927-bin-win-vulkan-x64.zip",
    "https://gh-proxy.com/https://github.com/ggml-org/llama.cpp/releases/download/b12927/llama-b12927-bin-win-vulkan-x64.zip",
]


def main() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    out_dir = repo_root / "engine" / "bin" / "llama"
    out_dir.mkdir(parents=True, exist_ok=True)
    exe_path = out_dir / "llama-server.exe"
    if exe_path.exists() and any(out_dir.glob("*.dll")):
        total_mb = sum(f.stat().st_size for f in out_dir.iterdir() if f.is_file()) / 1024 / 1024
        print(f"[ok] llama-server.exe already present ({total_mb:.1f} MB) in {out_dir}")
        return

    zip_path = out_dir / "llama-win-cpu.zip"
    last_err: Exception | None = None
    for url in URLS:
        for trust_env in (True, False):
            try:
                print(f"Downloading {url} (trust_env={trust_env})...")
                with httpx.Client(follow_redirects=True, timeout=120.0, trust_env=trust_env) as c:
                    with c.stream("GET", url, headers={"User-Agent": "MaskDesk-Build/0.5"}) as r:
                        r.raise_for_status()
                        with open(zip_path, "wb") as fh:
                            for chunk in r.iter_bytes(chunk_size=1024 * 512):
                                fh.write(chunk)
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                print(f"  failed: {exc}")
        if last_err is None:
            break

    if last_err is not None or not zip_path.exists():
        raise RuntimeError(f"Failed to download llama.cpp CPU zip: {last_err}")

    skip_dlls = {
        "llama-batched-bench-impl.dll",
        "llama-bench-impl.dll",
        "llama-cli-impl.dll",
        "llama-completion-impl.dll",
        "llama-fit-params-impl.dll",
        "llama-perplexity-impl.dll",
        "llama-quantize-impl.dll",
        "ggml-rpc.dll",
    }
    kept = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            name = Path(member.filename).name
            if not name or name.lower() in skip_dlls:
                continue
            if name.lower() == "llama-server.exe" or name.lower().endswith(".dll"):
                with zf.open(member) as src, open(out_dir / name, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                kept.append(name)
    zip_path.unlink(missing_ok=True)

    total_mb = sum(f.stat().st_size for f in out_dir.iterdir() if f.is_file()) / 1024 / 1024
    print(f"[ok] Extracted {len(kept)} minimal files ({total_mb:.1f} MB): {', '.join(sorted(kept))}")


if __name__ == "__main__":
    main()
