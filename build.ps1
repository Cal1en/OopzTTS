[CmdletBinding()]
param(
    [switch]$SkipInstall,
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$workspaceRoot = [System.IO.Path]::GetFullPath($PSScriptRoot)
$pythonPath = if ($Python) { (Resolve-Path -LiteralPath $Python).Path } else { Join-Path $workspaceRoot '.venv\Scripts\python.exe' }
$ffmpegPath = Join-Path $workspaceRoot 'bin\ffmpeg.exe'
$ffmpegLicensePath = Join-Path (Split-Path -Parent $ffmpegPath) 'LICENSE'
$buildRoot = Join-Path $workspaceRoot 'build'
$distRoot = Join-Path $workspaceRoot 'dist'
$artifactsRoot = Join-Path $workspaceRoot 'artifacts'
$buildStamp = '{0}-{1}' -f (Get-Date -Format 'yyyyMMdd-HHmmss-fff'), $PID
$runRoot = Join-Path $buildRoot $buildStamp
# Keep a working installation intact when rebuilding on the user's machine.
if (Test-Path -LiteralPath (Join-Path $distRoot 'OopzTTS')) {
    $distRoot = Join-Path $runRoot 'dist'
}
$packageRoot = Join-Path $distRoot 'OopzTTS'
$licenseRoot = Join-Path $runRoot 'licenses'
$transcriptStarted = $false
$originalBuildPath = $env:PATH

function Assert-WorkspaceOutput {
    param([Parameter(Mandatory = $true)][string]$OutputPath)
    $absolute = [System.IO.Path]::GetFullPath($OutputPath)
    $workspacePrefix = $workspaceRoot.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    if (-not $absolute.StartsWith($workspacePrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Output path is outside the workspace: $absolute"
    }
    if (Test-Path -LiteralPath $absolute) {
        $entry = Get-Item -LiteralPath $absolute -Force
        if (($entry.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing to write build output through a junction or symbolic link: $absolute"
        }
    }
}

function Invoke-PythonChecked {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    & $pythonPath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Python command failed with exit code $LASTEXITCODE. See the build transcript."
    }
}

foreach ($requiredPath in @($pythonPath, $ffmpegPath, $ffmpegLicensePath, (Join-Path $workspaceRoot 'main.py'), (Join-Path $workspaceRoot 'requirements.txt'))) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Required file is missing: $requiredPath"
    }
}
foreach ($outputPath in @($buildRoot, $distRoot, $packageRoot, $artifactsRoot, $runRoot, $licenseRoot)) {
    Assert-WorkspaceOutput -OutputPath $outputPath
}

Push-Location -LiteralPath $workspaceRoot
try {
    New-Item -ItemType Directory -Path $runRoot, $licenseRoot, $artifactsRoot -Force | Out-Null
    $logPath = Join-Path $artifactsRoot "build-$buildStamp.log"
    Start-Transcript -LiteralPath $logPath -Force | Out-Null
    $transcriptStarted = $true
    Write-Host "Build log: $logPath"

    if (-not $SkipInstall) {
        $requirementsPath = Join-Path $workspaceRoot 'requirements-lock.txt'
        if (-not (Test-Path -LiteralPath $requirementsPath)) {
            $requirementsPath = Join-Path $workspaceRoot 'requirements.txt'
        }
        Invoke-PythonChecked -Arguments @('-m', 'pip', 'install', '-r', $requirementsPath)
    }

    # Collect original license files and exact installed versions before bundling.
    # This code only writes inside this build run's licenses directory.
    @'
from importlib import metadata
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

destination = Path(sys.argv[1]).resolve()
ffmpeg = Path(sys.argv[2]).resolve()
ffmpeg_license = ffmpeg.with_name('LICENSE')
destination.mkdir(parents=True, exist_ok=True)
manifest = []


def safe_piece(value):
    return re.sub(r'[^A-Za-z0-9._-]+', '_', value) or '_'

for dist in sorted(metadata.distributions(), key=lambda item: item.metadata.get('Name', '').lower()):
    name = dist.metadata.get('Name', 'unknown')
    package_dir = destination / 'python-packages' / safe_piece(f'{name}-{dist.version}')
    copied = []
    for relative in dist.files or []:
        filename = Path(str(relative)).name.lower()
        if not filename.startswith(('license', 'licence', 'copying', 'notice', 'copyright')):
            continue
        source = Path(dist.locate_file(relative))
        if not source.is_file():
            continue
        pieces = [safe_piece(piece) for piece in str(relative).replace('\\', '/').split('/') if piece not in ('', '.', '..')]
        target = package_dir.joinpath(*pieces)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.append(str(target.relative_to(destination)))
    manifest.append({
        'name': name,
        'version': dist.version,
        'license': dist.metadata.get('License-Expression') or dist.metadata.get('License'),
        'homepage': dist.metadata.get('Home-page'),
        'project_urls': dist.metadata.get_all('Project-URL') or [],
        'license_files': copied,
    })

python_license = Path(sys.base_prefix) / 'LICENSE.txt'
if not python_license.is_file():
    raise RuntimeError(f'Python LICENSE.txt was not found: {python_license}')
shutil.copy2(python_license, destination / 'Python-LICENSE.txt')

ffmpeg_dir = destination / 'FFmpeg'
ffmpeg_dir.mkdir(exist_ok=True)
shutil.copy2(ffmpeg_license, ffmpeg_dir / 'LICENSE')
for option, filename in [('-version', 'version-and-configuration.txt'), ('-L', 'license-output.txt')]:
    result = subprocess.run([str(ffmpeg), option], capture_output=True, text=True, encoding='utf-8', errors='replace', check=True, timeout=20)
    (ffmpeg_dir / filename).write_text(result.stdout + result.stderr, encoding='utf-8')

(destination / 'python-packages.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
(destination / 'resolved-versions.txt').write_text('\n'.join(f"{item['name']}=={item['version']}" for item in manifest) + '\n', encoding='utf-8')
print(f'Collected original licenses and versions for {len(manifest)} installed distributions.')
'@ | & $pythonPath - $licenseRoot $ffmpegPath
    if ($LASTEXITCODE -ne 0) {
        throw "License collection failed with exit code $LASTEXITCODE."
    }

    $pyinstallerArguments = @(
        '-m', 'PyInstaller',
        '--onedir', '--windowed', '--noconfirm', '--noupx',
        '--name', 'OopzTTS',
        '--icon', (Join-Path $workspaceRoot 'assets\OopzTTS.ico'),
        '--version-file', (Join-Path $workspaceRoot 'tools\version.txt'),
        '--distpath', $distRoot,
        '--workpath', (Join-Path $runRoot 'pyinstaller'),
        '--specpath', $runRoot,
        '--add-binary', "$ffmpegPath;bin",
        '--add-data', "$ffmpegLicensePath;bin",
        '--hidden-import', 'PySide6.QtMultimedia',
        '--hidden-import', 'win32com.client',
        '--hidden-import', 'pythoncom',
        '--hidden-import', 'pywintypes',
        '--hidden-import', 'win32timezone',
        '--collect-data', 'certifi',
        '--collect-binaries', 'sherpa_onnx',
        '--hidden-import', 'sherpa_onnx.lib._sherpa_onnx',
        '--copy-metadata', 'edge-tts'
    )
    $unusedQtModules = @(
        'QtWebEngineCore', 'QtWebEngineWidgets', 'QtWebEngineQuick',
        'QtPdf', 'QtPdfWidgets', 'QtDesigner', 'QtCharts',
        'QtDataVisualization', 'Qt3DAnimation', 'Qt3DCore', 'Qt3DExtras',
        'Qt3DInput', 'Qt3DLogic', 'Qt3DRender', 'QtBluetooth', 'QtNfc',
        'QtPositioning', 'QtLocation', 'QtSensors', 'QtSerialBus',
        'QtSerialPort', 'QtRemoteObjects', 'QtTextToSpeech', 'QtHelp', 'QtSql',
        'QtTest', 'QtMultimediaWidgets', 'QtVirtualKeyboard'
    )
    foreach ($module in $unusedQtModules) {
        $pyinstallerArguments += @('--exclude-module', "PySide6.$module")
    }
    $pyinstallerArguments += (Join-Path $workspaceRoot 'main.py')
    # External tools can put incompatible ICU/OpenSSL DLLs on PATH. Qt uses
    # Windows' ICU; limit dependency discovery to this Python and Windows.
    $pythonBase = & $pythonPath -c 'import sys; print(sys.base_prefix)'
    if ($LASTEXITCODE -ne 0) { throw 'Could not locate the Python base runtime.' }
    $env:PATH = @((Split-Path -Parent $pythonPath), $pythonBase, (Join-Path $env:SystemRoot 'System32'), $env:SystemRoot) -join ';'
    Invoke-PythonChecked -Arguments $pyinstallerArguments
    $env:PATH = $originalBuildPath

    $exePath = Join-Path $packageRoot 'OopzTTS.exe'
    if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
        throw "PyInstaller completed without the expected executable: $exePath"
    }
    # The Python module exclusions do not filter Qt's native plugin discovery.
    # Remove only these exact optional files from this newly built directory.
    $qtRoot = Join-Path $packageRoot '_internal\PySide6'
    foreach ($relative in @('Qt6Pdf.dll','Qt6VirtualKeyboard.dll',
            'plugins\imageformats\qpdf.dll','plugins\platforminputcontexts\qtvirtualkeyboardplugin.dll')) {
        $optional = Join-Path $qtRoot $relative
        Assert-WorkspaceOutput -OutputPath $optional
        if (Test-Path -LiteralPath $optional -PathType Leaf) {
            Remove-Item -LiteralPath $optional
        }
    }
    $extra = Join-Path $workspaceRoot 'third_party\licenses'
    foreach ($required in @('Qt\GPL-3.0-only.txt','Qt\LGPL-3.0-only.txt')) {
        if (-not (Test-Path -LiteralPath (Join-Path $extra $required) -PathType Leaf)) {
            throw "Required notice missing: $required"
        }
    }
    Get-ChildItem -LiteralPath $extra | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $licenseRoot -Recurse -Force
    }
    Copy-Item -LiteralPath $licenseRoot -Destination $packageRoot -Recurse
    foreach ($document in @('START_HERE.txt','LICENSE','THIRD_PARTY_NOTICES.md','PRIVACY.md',
                            'DISCLAIMER.md','CHANGELOG.md','SECURITY.md')) {
        Copy-Item -LiteralPath (Join-Path $workspaceRoot $document) -Destination $packageRoot
    }
    [System.IO.File]::WriteAllText((Join-Path $packageRoot 'portable.flag'), "OopzTTS portable profile: ./data`n")
    Write-Host "Build complete: $exePath"
    Write-Host "Keep this directory pristine. Run diagnostics on an extracted copy."
}
finally {
    $env:PATH = $originalBuildPath
    if ($transcriptStarted) {
        Stop-Transcript | Out-Null
    }
    Pop-Location
}
