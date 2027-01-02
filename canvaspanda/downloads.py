"""Downloading llama.cpp and models for it, for computers that have none yet.

llama.cpp comes from its own releases on GitHub and the models from Hugging Face.
Everything goes into the folders llama.cpp and models in CanvasPanda's folder. Files
are checked against their published SHA-256. An interrupted download goes on where it
stopped the next time.
"""

from __future__ import annotations

import hashlib
import platform
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from . import config, llama
from .llama import Progress

RELEASES = "https://api.github.com/repos/ggml-org/llama.cpp/releases"
VC_RUNTIME = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
CHUNK = 1 << 20
TIMEOUT = (15, 60)  # seconds to connect, and without hearing anything
SPARE = 500_000_000  # bytes to leave free on the disk


class DownloadError(RuntimeError):
    """Says what went wrong, as a full sentence."""


@dataclass(frozen=True)
class Build:
    name: str
    what: str
    device: str  # what llama.cpp calls its graphics cards


BUILDS = (
    Build("ROCm", "AMD graphics cards (about 410 MB)", "ROCm"),
    Build("CUDA", "NVIDIA graphics cards (about 630 MB)", "CUDA"),
    Build("Vulkan", "AMD, Intel and NVIDIA; recommended for integrated graphics (about 30 MB)", "Vulkan"),
    Build("CPU", "no graphics card needed, but slowest (about 30 MB)", ""),
)


@dataclass(frozen=True)
class Offer:
    """A model to download. The version is fixed, so its size and checksum are too."""
    name: str
    about: str
    repo: str
    version: str
    file: str
    size: int
    sha256: str

    @property
    def what(self) -> str:
        return f"{self.size / 1e9:.1f} GB; {self.about}"


OFFERS = (
    Offer("DeepSeek V4 Pro Qwen3.5 4B", "a Qwen that others trained on DeepSeek's answers",
          "Jackrong/DeepSeek-V4-Pro-Qwen3.5-4B-MTP-GGUF", "950d1a61fff4fe224a62074a143d53d69bc69647",
          "DeepSeek-V4-Pro-Qwen3.5-4B-MTP-Q4_K_M.gguf", 2_783_447_712,
          "6249ca4e1ad979539b19756fcdd2e697782ff6c859594f2020d46ec18246e531"),
    Offer("Gemma 4 E4B", "by Google",
          "ggml-org/gemma-4-E4B-it-GGUF", "8903cb408c7df39cde2ed15fac397e6d7be92951",
          "gemma-4-E4B-it-Q4_0.gguf", 4_590_807_392,
          "a555b900214b477d8880e7832e0b8925e139b0159640036b09fe472b6f2097f2"),
    Offer("Qwen3.5 4B", "by Alibaba",
          "ggml-org/Qwen3.5-4B-GGUF", "8d43d974efc48399cb58957ad49c8b26bf5a109c",
          "Qwen3.5-4B-Q4_K_M.gguf", 3_032_091_584,
          "217002fa8008ef4fc6d548353a3aebef055a96e6ff8e0e2c0953ef8254a89c14"),
    Offer("Llama 3.2 3B", "by Meta, which has no 4B; weakest at finding homework",
          "unsloth/Llama-3.2-3B-Instruct-GGUF", "e7d0997e49c9cb00d88b4c1a6a16aa894b0bbc31",
          "Llama-3.2-3B-Instruct-Q4_K_M.gguf", 2_019_377_600,
          "6c99cc00ae910f6a532a80022cb4bc1939094527a089c29294b841c0bd87f74d"),
)


def get_model(offer: Offer, on_progress: Progress) -> str:
    """Download a model, unless it is here already. Returns its path."""
    path = llama.models_folder() / offer.file
    if not (path.is_file() and path.stat().st_size == offer.size):
        _download(f"https://huggingface.co/{offer.repo}/resolve/{offer.version}/{offer.file}",
                  path, offer.size, offer.sha256, on_progress)
    return str(path)


def install_llama(build: Build, on_progress: Progress) -> None:
    """Install a build of llama.cpp and use it, if it runs and sees a graphics card."""
    on_progress("finding the newest version")
    release = _release()
    folder = config.DATA_DIR / "llama.cpp"
    new = folder / f"{build.name}-{release['tag_name']}"
    shutil.rmtree(new, ignore_errors=True)
    installed = False
    try:
        for asset in _files_for(build, release["assets"]):
            # The cudart files have the same name in every release.
            path = folder / f"{release['tag_name']}-{asset['name']}"
            digest = (asset.get("digest") or "").removeprefix("sha256:")
            _download(asset["browser_download_url"], path, asset["size"], digest, on_progress)
            on_progress("unpacking")
            with zipfile.ZipFile(path) as packed:
                packed.extractall(new)
            path.unlink()
        on_progress("checking that it runs")
        server = next(new.rglob(llama.SERVER_NAME), None)
        devices = llama.devices(str(server)) if server else None
        if devices is None:
            raise DownloadError("llama.cpp was downloaded, but it doesn't run on this computer. It may "
                                f"need Microsoft's Visual C++ runtime: {VC_RUNTIME}")
        device = next((d for d in devices if d.startswith(build.device)), "") if build.device else ""
        if build.device and not device:
            raise DownloadError(f"The {build.name} version can't see a graphics card it can use here. "
                                "Update your graphics driver, or choose another: Vulkan works with most cards.")
        llama.save_state(server=str(server), device=device)
        installed = True
    except (OSError, zipfile.BadZipFile) as exc:
        raise DownloadError(f"llama.cpp couldn't be installed: {exc}") from exc
    finally:
        if not installed:
            shutil.rmtree(new, ignore_errors=True)
    for old in folder.iterdir():  # other versions, and what is left of their downloads
        if old.is_file():
            old.unlink(missing_ok=True)
        elif old != new:
            shutil.rmtree(old, ignore_errors=True)


def _release() -> dict[str, Any]:
    """The newest release with programs in it.

    The one marked latest can have only nightly-tag.txt, which names the one with them.
    """
    try:
        release = _get(f"{RELEASES}/latest").json()
        for asset in release["assets"]:
            if asset["name"] == "nightly-tag.txt":
                tag = _get(asset["browser_download_url"]).text.strip()
                if re.fullmatch(r"[\w.-]+", tag):
                    release = _get(f"{RELEASES}/tags/{tag}").json()
        if not _has_programs(release):
            release = next(filter(_has_programs, _get(f"{RELEASES}?per_page=10").json()), None)
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        raise DownloadError(f"llama.cpp's downloads couldn't be reached: {_short(exc)}.") from exc
    if not release:
        raise DownloadError("llama.cpp has no downloads for Windows right now. Try again later.")
    return release


def _has_programs(release: dict[str, Any]) -> bool:
    return any("-bin-win-cpu-" in asset["name"] for asset in release["assets"])


def _get(url: str) -> requests.Response:
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    return response


def _files_for(build: Build, assets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What to download for a build: one file, or two for CUDA."""
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    kind = {"ROCm": r"(?:rocm|hip)[\w.-]*", "CUDA": r"cuda-([\d.]+)"}.get(build.name, build.name.lower())
    found = {}
    for asset in assets:
        if match := re.fullmatch(rf"llama-.+-bin-win-{kind}-{arch}\.zip", asset["name"]):
            found[match[1] if build.name == "CUDA" else ""] = asset
    if not found:
        raise DownloadError(f"llama.cpp has no {build.name} version for this kind of computer.")
    if build.name != "CUDA":
        return [found[""]]
    versions = sorted(found, key=lambda v: [int(part) for part in v.split(".") if part])
    version = versions[0] if _needs_old_cuda() else versions[-1]
    runtime = [a for a in assets if a["name"] == f"cudart-llama-bin-win-cuda-{version}-{arch}.zip"]
    return [found[version], *runtime]


def _needs_old_cuda() -> bool:
    """Whether CUDA 13 can't be used: before the GTX 16 series, or with a driver before 580."""
    try:
        done = subprocess.run(
            ["nvidia-smi", "--query-gpu=compute_cap,driver_version", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
            creationflags=0x08000000 if llama.WINDOWS else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    cards = re.findall(r"^([\d.]+), (\d+)", done.stdout, re.M)
    return bool(cards) and not any(float(card) >= 7.5 and int(driver) >= 580 for card, driver in cards)


def _download(url: str, path: Path, size: int, sha256: str, on_progress: Progress) -> None:
    part = path.with_name(path.name + ".part")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        have = part.stat().st_size if part.is_file() else 0
        if shutil.disk_usage(path.parent).free < size - have + SPARE:
            raise DownloadError(f"There isn't enough space on the disk. It needs {(size + SPARE) / 1e9:.1f} GB.")
        if have < size:
            _fetch(url, part, have, size, on_progress)
        on_progress("checking the download")
        if part.stat().st_size != size or (sha256 and _sha256(part, on_progress) != sha256):
            part.unlink()
            raise DownloadError("The download was damaged. Try again.")
        part.replace(path)
    except requests.RequestException as exc:
        raise DownloadError(f"The download stopped: {_short(exc)}. Choose it again to go on from there.") from exc
    except OSError as exc:
        raise DownloadError(f"The download couldn't be saved: {exc}") from exc


def _fetch(url: str, part: Path, have: int, size: int, on_progress: Progress) -> None:
    headers = {"Accept-Encoding": "identity", **({"Range": f"bytes={have}-"} if have else {})}
    with requests.get(url, headers=headers, stream=True, timeout=TIMEOUT) as response:
        response.raise_for_status()
        if response.status_code != 206:
            have = 0  # it sends everything again
        with open(part, "ab" if have else "wb") as file:
            for chunk in response.iter_content(CHUNK):
                file.write(chunk)
                have += len(chunk)
                on_progress(f"{100 * have // size}% of {_size(size)}")
    if have < size:
        raise requests.ConnectionError("the connection was lost")


def _sha256(path: Path, on_progress: Progress) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while chunk := file.read(CHUNK):
            digest.update(chunk)
            on_progress("checking the download")
    return digest.hexdigest()


def _size(count: int) -> str:
    return f"{count / 1e9:.1f} GB" if count >= 1e9 else f"{count / 1e6:.0f} MB"


def _short(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if response is not None:
        return f"the website answered {response.status_code}"
    if isinstance(exc, requests.RequestException):
        return "check your internet connection"
    return "it sent something unexpected"
