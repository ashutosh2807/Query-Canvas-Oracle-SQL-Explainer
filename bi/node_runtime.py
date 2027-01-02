"""Find BI's Node runtime. Only the explicit setup command downloads files."""
import argparse
from functools import lru_cache
from hashlib import file_digest
import os
from pathlib import Path
import shutil
import tempfile
from urllib.request import urlopen
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
VERSION = "v24.24.0"
PACKAGE = f"node-{VERSION}-win-x64"
PORTABLE = ROOT / "runtime" / PACKAGE
URL = f"https://nodejs.org/dist/{VERSION}/{PACKAGE}.zip"
# https://nodejs.org/dist/v24.24.0/SHASUMS256.txt
ARCHIVE_SHA256 = "97cde0e6f2bfc44422cdb37ea507ca06f257b8bd70852ee532d44684e46561fc"
EXE_SHA256 = "48d1892809ac34d21aed7b21b3fbf6d6a4273b34a6637215e02f2d8fcefcb38e"
LICENSE_SHA256 = "64baf6633cdbe45fcb8c0cabcb9c278b325b1ff1f828b51481d4e4e2b4c8c7c6"


def executable():
    configured = os.environ.get("DATACANVAS_NODE", "").strip()
    if configured:
        return configured
    if WINDOWS and PORTABLE.is_dir():
        return str(PORTABLE / "node.exe")
    found = shutil.which("node")
    if found:
        return found
    # Windows services can inherit a different PATH than the installer.
    if WINDOWS:
        for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            if os.environ.get(key):
                path = Path(os.environ[key]) / "nodejs" / "node.exe"
                if path.is_file():
                    return str(path)
    return "node"


def _verify(path, expected):
    with path.open("rb") as source:
        if file_digest(source, "sha256").hexdigest() != expected:
            raise ValueError(f"Checksum mismatch for {path.name}. Use the official {PACKAGE}.zip.")


def verify_portable(folder):
    _verify(folder / "node.exe", EXE_SHA256)
    _verify(folder / "LICENSE", LICENSE_SHA256)


@lru_cache(maxsize=1)
def _verified(folder, exe_mtime, license_mtime):
    # Recheck a copied or replaced runtime without hashing 90 MB per calculation.
    verify_portable(folder)


def verify_selected(path):
    if Path(path) == PORTABLE / "node.exe":
        try:
            _verified(PORTABLE, Path(path).stat().st_mtime_ns, (PORTABLE / "LICENSE").stat().st_mtime_ns)
        except (OSError, ValueError) as error:
            raise ValueError("The portable BI runtime is missing or damaged. "
                             "Restore its node.exe and LICENSE from the verified bundle.") from error


def prepare(archive=None):
    """Stage only the executable and its license, then publish them together."""
    if PORTABLE.exists():
        verify_portable(PORTABLE)
        return
    PORTABLE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=PORTABLE.parent) as temp:
        if archive is None:
            archive = Path(temp) / (PACKAGE + ".zip")
            print(f"Downloading {URL}")
            with urlopen(URL, timeout=60) as response, archive.open("xb") as target:
                shutil.copyfileobj(response, target)
        _verify(archive, ARCHIVE_SHA256)
        staged = Path(temp) / "verified"
        staged.mkdir()
        with ZipFile(archive) as package:
            for filename in ("node.exe", "LICENSE"):
                with package.open(f"{PACKAGE}/{filename}") as src, (staged / filename).open("xb") as dst:
                    shutil.copyfileobj(src, dst)
        verify_portable(staged)
        staged.rename(PORTABLE)


def bundle():
    """Create a project-relative ZIP for copying to an offline server."""
    output = ROOT / "dist" / f"DATACanvas-{PACKAGE}.zip"
    output.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staged = Path(temp) / output.name
        with ZipFile(staged, "w", ZIP_DEFLATED) as archive:
            for name in ("node.exe", "LICENSE"):
                path = PORTABLE / name
                archive.write(path, path.relative_to(ROOT))
        staged.replace(output)
    return output


def main():
    parser = argparse.ArgumentParser(description="Prepare the portable Windows x64 BI formula runtime.")
    parser.add_argument("--archive", type=Path, help=f"Use a local {PACKAGE}.zip instead of downloading it.")
    parser.add_argument("--bundle", action="store_true", help="Also create a ZIP for an offline DATACanvas server.")
    args = parser.parse_args()
    try:
        prepare(args.archive)
        print(f"Verified {PORTABLE}")
        if args.bundle:
            print(f"Offline ZIP: {bundle()}")
    except (OSError, ValueError, BadZipFile, KeyError) as error:
        parser.exit(1, f"Could not prepare the BI runtime. {error}\n")


if __name__ == "__main__":
    main()
