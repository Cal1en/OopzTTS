# 第三方组件与源码获取方式

**OopzTTS v0.1.1 · Windows x64**

本项目自有代码采用 [MITNC-1.0 许可证](LICENSE)。该许可的限制不适用于以下第三方组件，也不限制其许可授予的修改、替换、调试和重新链接权利。下列软件、模型、服务和内容由各自权利人提供，分别适用其许可或服务条款。文件夹路径按解压后的 Windows 发行包书写。

**本发行版使用 LGPL 许可的 Qt、PySide6、Shiboken6、FFmpeg、LAME 和 edge-tts。** 你可以依照相应许可修改、替换这些库，重新链接或重新构建程序，并为调试所做修改而进行逆向工程。项目不限制这些权利。

## 获取对应源码

- [OopzTTS v0.1.1 源码和 Windows 构建脚本](https://github.com/Cal1en/OopzTTS/tree/v0.1.1)包含应用源代码、依赖版本和打包方法。
- [FFmpeg 命令行工具与 LAME 的对应源码及构建脚本](https://github.com/Cal1en/OopzTTS/releases/download/v0.1.1/OopzTTS-FFmpeg-8.1.4-sources.zip)作为同一版本的独立下载附件提供。使用软件无需下载源码。
- 下文列出库的直接源码地址。发行包的 `licenses/sources.json` 同时提供归档名、下载地址与 SHA-256。`licenses/sources.sha256` 可用于校验。仓库内的补充许可材料位于 [third_party/licenses](https://github.com/Cal1en/OopzTTS/tree/v0.1.1/third_party/licenses)。
- 若对应源码链接失效，请在[项目反馈](https://github.com/Cal1en/OopzTTS/issues)中注明发行版本、组件及归档名，申请恢复下载。无需附带个人配置、频道截图或录音。

## 音频处理与播放

| 用途 | 实际组件 | 许可与材料 |
| --- | --- | --- |
| 音频解码、响度处理、MP4 提取 | 独立子进程 `_internal/bin/ffmpeg.exe`，FFmpeg 8.1.4 | LGPL 2.1 或更新版本。见 `licenses/FFmpeg` 中的许可证、配置和许可输出 |
| MP3 编码 | [LAME](https://lame.sourceforge.io/) 3.100，随上述工具编译 | 见 `licenses/LAME/COPYING.txt` 与 `LICENSE.txt`，对应源码与重建方法在同一工具源码附件中 |
| Qt Multimedia 播放后端 | FFmpeg 9.0.1 的五个动态库 | LGPL 2.1 或更新版本。见 `licenses/Qt-FFmpeg`，其中 `configuration.txt` 记录配置与二进制摘要 |

本产品使用 FFmpeg 项目的代码和 LAME MP3 编码器。部分代码基于 Independent JPEG Group 的工作。有关组件请参阅 [FFmpeg 许可信息](https://ffmpeg.org/legal.html)和 [LAME 项目](https://lame.sourceforge.io/)。

Qt 随附的媒体动态库由上游构建，本项目未对其作修改。对应材料为 [FFmpeg 9.0.1](https://ffmpeg.org/releases/ffmpeg-9.0.1.tar.gz)、[zlib 1.3.1](https://codeload.github.com/madler/zlib/tar.gz/refs/tags/v1.3.1) 和 [Qt 构建脚本](https://github.com/qt/qt5/blob/v6.12.0/coin/provisioning/common/windows/install-ffmpeg.ps1)。替换播放库时，关闭程序，在副本的 `_internal/PySide6` 下成套替换接口兼容的 `avcodec-63`、`avformat-63`、`avutil-61`、`swresample-7` 和 `swscale-10` DLL。独立命令行工具可在其原位置单独替换。

## Qt、PySide6 与 Shiboken6

这些组件使用 6.12.0 社区发行版，按 LGPL 3.0 使用。版权归 The Qt Company Ltd. 和其他贡献者。完整的 GNU LGPLv3、GPLv3 文本见 `licenses/Qt/LGPL-3.0-only.txt` 和 `licenses/Qt/GPL-3.0-only.txt`。同目录的归属文件依据上游模块的第三方声明汇集，包含部分按平台或构建选项选择的组件。软件渲染依赖另见 Mesa 和 LLVM 的许可文件。

| 模块 | 上游源码 |
| --- | --- |
| Python 绑定与 Shiboken | [pyside-setup 6.12.0](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.0-src/pyside-setup-everywhere-src-6.12.0.tar.xz) |
| Core、Gui、Widgets、Network、OpenGL | [qtbase](https://download.qt.io/archive/qt/6.12/6.12.0/submodules/qtbase-everywhere-src-6.12.0.tar.xz) |
| 音频播放 | [qtmultimedia](https://download.qt.io/archive/qt/6.12/6.12.0/submodules/qtmultimedia-everywhere-src-6.12.0.tar.xz) |
| QML、Quick、构建工具 | [qtdeclarative](https://download.qt.io/archive/qt/6.12/6.12.0/submodules/qtdeclarative-everywhere-src-6.12.0.tar.xz) · [qtshadertools](https://download.qt.io/archive/qt/6.12/6.12.0/submodules/qtshadertools-everywhere-src-6.12.0.tar.xz) |
| 图像与图标插件 | [qtimageformats](https://download.qt.io/archive/qt/6.12/6.12.0/submodules/qtimageformats-everywhere-src-6.12.0.tar.xz) · [qtsvg](https://download.qt.io/archive/qt/6.12/6.12.0/submodules/qtsvg-everywhere-src-6.12.0.tar.xz) |
| 构建配置与脚本 | [Qt 6.12.0 构建仓库](https://codeload.github.com/qt/qt5/tar.gz/refs/tags/v6.12.0) |

Qt 使用动态链接。在备份副本中替换 `_internal/PySide6`、`_internal/shiboken6` 下相匹配的 x64 动态库与插件即可测试兼容构建。若修改 Python 模块或改变接口，请安装修改后的依赖并重新打包。参阅 [Qt 开源许可](https://www.qt.io/development/open-source-lgpl-obligations)与 [Qt for Python 官方文档](https://doc.qt.io/qtforpython-6/)。

## 语音合成

- **edge-tts 7.3.1** 采用 LGPLv3，其中 `src/edge_tts/srt_composer.py` 单独采用 MIT。见 `licenses/python-packages/edge-tts-7.3.1` 和 [PyPI 对应源码](https://files.pythonhosted.org/packages/a3/ce/14e713ba774063e00444a091eb790539fe0d848a9d8df35fd81a7639a28e/edge_tts-7.3.1.tar.gz)。修改该库时，在已安装锁定依赖的构建环境中安装修改后的包，再执行 `build.ps1 -SkipInstall`，防止构建脚本将其替换回锁定版本。
- **[sherpa-onnx 与 sherpa-onnx-core 2.0.3](https://github.com/k2-fsa/sherpa-onnx/tree/v2.0.3)** 采用 Apache 2.0。见 `licenses/sherpa-onnx` 下的许可证和上游构建依赖归属文本。
- **[ONNX Runtime 1.28.2](https://github.com/microsoft/onnxruntime/tree/v1.28.2)** 采用 MIT。Microsoft 和其他贡献者的声明见 `licenses/ONNX-Runtime/LICENSE.txt` 与 `ThirdPartyNotices.txt`。
- **Kokoro** 由用户按需从 [sherpa-onnx 语音模型发布页](https://github.com/k2-fsa/sherpa-onnx/releases/tag/tts-models)下载 `kokoro-int8-multi-lang-v1_1`。发行包不含模型。权重请参阅 [Kokoro 中文模型卡](https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh)，附属数据和词典分别按其原有条款使用。
- **Windows SAPI** 使用系统提供的接口和已安装的语音，系统音色不随应用分发。

## Python 和其他依赖

CPython 3.13.9 及随附组件的许可见 `licenses/Python-LICENSE.txt`。其中包括 Windows 构建所含 Microsoft 可分发代码的相关限制。Microsoft Visual C++ 运行库归 Microsoft Corporation 所有，再分发时请遵守相应许可。OpenSSL 3.0.18 的许可见 `licenses/OpenSSL`。

| 组件 | 许可 |
| --- | --- |
| pywin32 | PSF 风格许可及组件随附条款 |
| aiohttp | Apache 2.0 和 MIT |
| aiosignal、frozenlist、multidict、yarl | Apache 2.0 |
| aiohappyeyeballs、typing_extensions | PSF 2.0 |
| attrs、tabulate、altgraph、pefile、setuptools | MIT |
| certifi | MPL 2.0，见 [2026.10.23 对应源码](https://files.pythonhosted.org/packages/fd/11/b524cbd9bbdaca58608e4cf4053fd463417549e1959fa8d3aa18319f9555/certifi-2026.10.23.tar.gz) |
| idna、pywin32-ctypes | BSD 3-Clause |
| propcache | Apache 2.0，见随附许可 |
| packaging | Apache 2.0 或 BSD 2-Clause |
| PyInstaller | GPLv2 或更新版本，附打包应用的特别许可例外 |
| pyinstaller-hooks-contrib | 见安装包所附原始许可证和例外条款 |

发行包 `licenses/python-packages.json` 和 `licenses/python-packages` 记录构建环境元数据及软件包自带的许可文本。清单也可能列出构建工具和未装入程序的可选模块。单个软件包的元数据未列出许可文件时，请同时查阅上面的补充归属和源码材料。

## 音效、在线服务与视觉设计

- 公开版的音效库为空。[Myinstants](https://www.myinstants.com/) 的搜索结果、用户导入的文件和转换得到的音频由相应权利人授权。请确认自己有权使用、播放和分享这些内容。
- 在线服务独立运营。开源库的许可不包含对 Microsoft 在线语音服务或其他第三方服务的使用授权、可用性承诺或对生成内容的权利保证。联网时发送的信息见[隐私说明](PRIVACY.md)。
- 项目页面的原创图形使用思源黑体、Oswald 和 Rajdhani 的字形。相关字体版权归各自权利人，项目不分发字体文件。商标、产品名称和服务标识归各自权利人所有。
