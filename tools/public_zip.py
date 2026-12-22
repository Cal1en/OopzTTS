"""Package a clean Windows build. Never read a user profile or migration snapshot."""
import argparse
import hashlib
from pathlib import Path, PurePosixPath
import stat
import zipfile


ROOT = Path(__file__).resolve().parent
REQUIRED = {"OopzTTS.exe", "portable.flag", "LICENSE", "START_HERE.txt",
            "PRIVACY.md", "DISCLAIMER.md", "THIRD_PARTY_NOTICES.md",
            "_internal/bin/ffmpeg.exe", "_internal/base_library.zip",
            "licenses/FFmpeg/LICENSE", "licenses/Qt/LGPL-3.0-only.txt",
            "licenses/Qt/GPL-3.0-only.txt"}
MEDIA = set(".mp3 .mp4 .wav .m4a .opus .webm .avi .flac .mkv .audio .aac .ogg .mov .wma .aif .aiff .mid .midi .amr".split())
FORBIDDEN = MEDIA | set(".lnk .tmp .log .bak .lock .onnx .part .7z .rar .pfx .p12 .key .db .sqlite .env .dmp".split())
PRIVATE = {"data", "cache", "models", "sounds", "legacy-sounds", "state.json",
           "exports", ".git", "log", "logs", "artifacts", "library-migration.json", "__pycache__"}


def check_name(name: str):
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or name != path.as_posix()
            or any(c in name for c in "\\:\r\n") or ".." in path.parts
            or any(part.lower() in PRIVATE for part in path.parts)
            or path.suffix.lower() in FORBIDDEN):
        raise ValueError(f"Forbidden package entry: {name}")


def digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(folder: Path):
    paths = {}
    for entry in [folder, *folder.rglob("*")]:
        if entry.is_symlink() or getattr(entry.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Reparse points and links are not permitted")
        if entry == folder:
            continue
        key = entry.relative_to(folder).as_posix()
        check_name(key)
        if entry.is_dir():
            continue
        if not entry.is_file():
            raise ValueError(key)
        with entry.open("rb") as stream:
            header = stream.read(16)
            if (header.startswith((b"ID3", b"OggS", b"fLaC")) or header[4:8] == b"ftyp"
                    or header[8:12] in (b"WAVE", b"AVI ")):
                raise ValueError(f"Media data in {key}")
            stream.seek(0)
            paths[key] = digest(stream)
    if len(paths) != len({name.casefold() for name in paths}):
        raise ValueError("Duplicate filename")
    return paths


def package(folder: Path, target: Path):
    if not folder.is_dir() or target.resolve().is_relative_to(folder.resolve()):
        raise ValueError("Choose a build directory and a separate output path")
    approved = set((ROOT / "windows-files.txt").read_text(encoding="utf-8").splitlines())
    paths = inventory(folder)
    if not REQUIRED <= paths.keys() or set(paths) != approved:
        raise ValueError(f"Review changes to the package inventory: {sorted(approved ^ paths.keys())}")
    with zipfile.ZipFile(folder / "_internal/base_library.zip") as lib:
        for name in lib.namelist():
            check_name(name)
            if not name.endswith(".pyc"):
                raise ValueError(name)
    if (folder / "portable.flag").read_text(encoding="utf-8").strip() != "OopzTTS portable profile: ./data":
        raise ValueError("Invalid portable flag")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".zip.part")
    if target.exists() or partial.exists():
        raise FileExistsError("Choose a new release path")
    with zipfile.ZipFile(partial, "x", zipfile.ZIP_DEFLATED, compresslevel=7) as z:
        for name in sorted(paths):
            z.write(folder / name, "OopzTTS/" + name)
    with zipfile.ZipFile(partial) as z:
        if z.namelist() != ["OopzTTS/" + k for k in sorted(paths)]:
            raise ValueError("Archive contents changed")
        for name, expected in paths.items():
            with z.open("OopzTTS/" + name) as stream:
                if digest(stream) != expected:
                    raise ValueError(f"Archive verification failed for {name}")
    partial.rename(target)
    with target.open("rb") as stream:
        print(digest(stream), target.name, f"({len(paths)} files)")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    package(args.folder, args.output)
