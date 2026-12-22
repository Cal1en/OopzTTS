"""Create a standard Windows ZIP and independently extract/verify every file."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import zipfile


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            result.update(chunk)
    return result.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--package', type=Path, required=True)
    parser.add_argument('--zip', type=Path, required=True)
    parser.add_argument('--extract', type=Path, required=True)
    args = parser.parse_args()
    package = args.package.resolve()
    destination = args.zip.resolve()
    extracted = args.extract.resolve()
    if destination.exists() or extracted.exists():
        raise SystemExit('Refusing to overwrite an existing archive or extraction directory')
    if (package / 'EXPORT_INCOMPLETE.txt').exists():
        raise SystemExit('Export is incomplete')
    files = sorted(p for p in package.rglob('*') if p.is_file())
    for path in files:
        if path.is_symlink():
            raise SystemExit('Unexpected symbolic link in package')
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = destination.with_suffix('.zip.partial')
    if pending.exists():
        raise SystemExit('Partial archive already exists')
    with zipfile.ZipFile(pending, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        for path in files:
            archive.write(path, PurePosixPath('OopzTTS', path.relative_to(package).as_posix()))
    with zipfile.ZipFile(pending) as archive:
        for info in archive.infolist():
            parts = PurePosixPath(info.filename).parts
            if not parts or parts[0] != 'OopzTTS' or '..' in parts or ':' in info.filename or '\\' in info.filename:
                raise SystemExit('Unsafe archive path')
        failure = archive.testzip()
        if failure:
            raise SystemExit(f'Archive CRC failed: {failure}')
        archive.extractall(extracted)
    unpacked = extracted / 'OopzTTS'
    verified = 0
    for source in files:
        copy = unpacked / source.relative_to(package)
        if not copy.is_file() or source.stat().st_size != copy.stat().st_size or digest(source) != digest(copy):
            raise SystemExit(f'Extraction verification failed: {source.relative_to(package)}')
        verified += 1
    manifest = json.loads((unpacked / 'portable-manifest.json').read_text(encoding='utf-8'))
    for item in manifest['files']:
        if digest(unpacked / item['path']) != item['sha256']:
            raise SystemExit(f'Manifest verification failed: {item["path"]}')
    pending.rename(destination)
    report = {'ok': True, 'archive': str(destination), 'bytes': destination.stat().st_size,
              'sha256': digest(destination), 'verified_files': verified, 'extracted': str(unpacked),
              'counts': manifest['counts']}
    destination.with_suffix('.verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))


if __name__ == '__main__':
    main()
