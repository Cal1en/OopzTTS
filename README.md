<p align="center">
  <img src="assets/banner/hero.svg" width="100%" alt="OopzTTS · 语音与音效控制台 · Windows x64">
</p>

<p align="center">
  <a href="https://github.com/Cal1en/OopzTTS/releases/download/v0.1.1/OopzTTS-v0.1.1-Windows-x64.zip"><img src="assets/banner/download.svg" width="320" alt="下载 OopzTTS Windows x64 便携版"></a>
</p>

<p align="center">
  <a href="#start">快速开始</a>　 /　 <a href="#keys">快捷键</a>　 /　 <a href="#faq">常见问题</a>　 /　 <a href="https://github.com/Cal1en/OopzTTS/releases">所有版本</a>
</p>

<img src="assets/sections/01.svg" width="100%" alt="01 项目介绍 · Overview">

你是否有遇到过深夜打游戏因担心打扰家人而 **不方便开麦** 的情况？

如果和朋友们玩的游戏 **没办法在公屏打字交流**，比如卫戍协议和杀戮尖塔，你就只能发消息给其中一名队友，TA 再帮你向其他队友转述，这个过程实在是太麻烦了。

因此，在 GPT 大人的帮助下，我制作了 **OopzTTS** ：通过借助 Oopz 自带的**伴奏功能**，**OopzTTS** 能够将你要说的话通过**文本转语音**的方式在频道内播放，从而尽可能简化了上述的沟通流程。

在使用 **OopzTTS** 时，只需要在 Oopz 伴奏中选中 **OopzTTS · 语音与音效控制台** 即可。 **OopzTTS** 也内置了**播放自定义音效**的功能，您可以自行导入各类 MP4 / MP3 / WAV 文件，支持对音效进行重命名、分组、拖动排序等操作，甚至可以为每个音效自定义**快捷键**组合，一键播放指定的音效（最好**以管理员身份运行**，不然有可能按了快捷键没反应），*尤其适用于打游戏打到一半突然播放玩机器的语录或者一些奇怪的b动静*。

<img src="assets/sections/02.svg" width="100%" alt="02 获取软件 · Download">

**[下载 Windows x64 便携包](https://github.com/Cal1en/OopzTTS/releases/download/v0.1.1/OopzTTS-v0.1.1-Windows-x64.zip)**　·　[校验文件](https://github.com/Cal1en/OopzTTS/releases/download/v0.1.1/SHA256SUMS.txt)　·　[更新记录](CHANGELOG.md)

适用于 Windows 10 / 11 64 位，下载解压后双击 **OopzTTS.exe** 即可完成安装。

在线语音需要联网，离线模型可按需下载。

<details>
<summary>如何确认下载完整？</summary>

在下载目录打开 PowerShell，运行以下命令，将结果与同一版本的 SHA256SUMS.txt 对照。

```powershell
Get-FileHash -Algorithm SHA256 .\OopzTTS-v0.1.1-Windows-x64.zip
```

GitHub 自动生成的 Source code 和 FFmpeg 源码附件供开发者使用。运行程序请下载文件名含 Windows-x64 的 ZIP。此版本未使用代码签名证书，建议通过本仓库的 Releases 获取。

</details>

<img src="assets/sections/03.svg" width="100%" alt="03 功能展示 · Features">

### 文本朗读

支持晓晓、云希等在线音色，Windows 本机语音和可选的 Kokoro 中文男女声。常用语一点即播，最近 100 条发言可重播或收藏。连续发言时，程序会通过添加进播放队列的方式提前准备下一条。

![语音页，左侧是常用语、输入框和最近发言，右侧是播放队列与调音台](assets/screenshots/voice.png)

### 把常用音效留在手边

将 MP3、WAV 或 MP4 拖进窗口。导入 MP4 时，程序会提取第一条音轨并生成 MP3，保留原视频。可以重命名、分组、搜索和拖动排序，也可从 Myinstants 搜索收藏，或导入可信的音频直链。

<details>
<summary>查看首次打开时的音效库</summary>

![空白音效库，支持在线搜索、导入文件与链接](assets/screenshots/sound.png)

</details>

### 调音台

文字与音效按提交顺序播放。分别拖动语音、音效和总输出推子，双击恢复到 0 dB，点 **M** 静音。程序按 −18 LUFS、真峰值上限 −3 dBTP 的目标进行响度处理，自动增益最多 +12 dB。短促音效可能无法达到目标响度。

<a id="start"></a>
<img src="assets/sections/04.svg" width="100%" alt="04 快速开始 · Quick start">

1. 启动 OopzTTS，选择音色，输入「你想说的话」并按下 <kbd>Enter</kbd>。<kbd>Shift</kbd> + <kbd>Enter</kbd> 可以换行。
2. 打开 Oopz 的 **伴奏 → 更多音源**，选择 **OopzTTS · 语音与音效控制台**。。
3. 由于 Oopz 无法通过监听的方式调整伴奏音量，因此建议从较低的音量开始，确认队友能听见朗读，并调整 Oopz 的伴奏音量或调音台的推子。
4. 在 **设置** 中播放校准语音与音效，按队友反馈调整并保存校准预设。Oopz 内的伴奏滑块需要手动调整。

> [!IMPORTANT]
> **OopzTTS** 中的所有播放都会通过伴奏送进频道，包括在线试听和校准音。右侧电平表反映本机程序输出，无法直接测量队友耳机里的响度。

<a id="keys"></a>
<img src="assets/sections/05.svg" width="100%" alt="05 快捷键系统 · Key bindings">

打开 **我的音效 → 编辑 → 录制**，先按住前缀键，再按下触发键。松开全部按键后保存。也可以在 **设置 → 全局音效快捷键** 里单独录制暂停和停止组合。

| 组合示例 | 效果 |
| --- | --- |
| <kbd>O</kbd> + <kbd>小键盘 1</kbd> | 播放第一条绑定的音效。保持按住 O，可以继续按其他已绑定数字。 |
| <kbd>O</kbd> + <kbd>小键盘 0</kbd> | 暂停或恢复快捷键触发，已经排队的内容继续播放。 |
| <kbd>O</kbd> + <kbd>小键盘 .</kbd> | 立即停止播放、取消准备并清空队列。暂停音效快捷键后仍有效。 |
| <kbd>Ctrl</kbd> + <kbd>.</kbd> | 窗口处于前台时停止全部。 |

前三组为录制示例，首次运行没有预设全局组合。小键盘与主键盘数字区分别识别。按键会同时传给游戏，请避开常用操作。录制期间不会触发播放或停止。

![全局快捷键设置示例，展示音效库位置、暂停及停止组合](assets/screenshots/settings.png)

<a id="faq"></a>
<img src="assets/sections/06.svg" width="100%" alt="06 常见问题 · FAQ">

<details>
<summary>能听见声音，但 Oopz 音源列表里找不到程序？</summary>

让程序朗读一段稍长的文字，在播放过程中重新打开音源列表。检查当前播放设备和系统混音器。切换设备或重启程序后可能需要重新选取。源码运行时可能显示为 Python。

</details>

<details>
<summary>在线语音慢，或不想自动切换为 Windows 音色？</summary>

在线音色会预先连接服务，重复句子优先复用本地缓存。可以在设置中选择 2、4、10 秒等待时间，或关闭超时回退。选用本地女声或男声时，首次需要下载约 140 MiB 的 Kokoro 语音包，下载完成后可离线使用（这个语音包巨难听，建议别用，或者自定义）。

</details>

<details>
<summary>游戏里按组合没反应？</summary>

请使用 **以管理员身份运行**该程序；让程序保持运行，检查全局快捷键开关和录制结果。先在其他窗口测试，再在游戏中试同一组键。前缀键要先按，重新启用后请先松开所有组合键。部分游戏、系统保留键及键盘硬件可能限制输入。

</details>

<details>
<summary>怎么备份、迁移或升级？</summary>

退出程序，备份同目录的 data 文件夹和自定义音效目录。将新版解压到新文件夹，保留新版 portable.flag，把旧版的 data 复制进去。如需更换设备，先确认外部音效库可访问，或者先在设置中迁回便携目录内的 data\\sounds。请勿把运行过的目录直接分享给别人。

</details>

<details>
<summary>在线搜索被限流或找不到音效？</summary>

搜索和翻页共用请求额度。收到限流提示时请等待页面给出的时间。中文关键词覆盖取决于提供方，也可以直接导入本地文件。仅导入有权使用的内容。

</details>

<img src="assets/sections/07.svg" width="100%" alt="07 开发指南 · Development">

开发环境为 Windows x64、Python 3.13、PySide6。可从同版本便携包把 `_internal\bin` 中的 `ffmpeg.exe` 与 `LICENSE` 拷至仓库根目录的 `bin`，或按 [FFmpeg 对应源码包](https://github.com/Cal1en/OopzTTS/releases/download/v0.1.1/OopzTTS-FFmpeg-8.1.4-sources.zip) 内的说明自行构建。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe main.py --data-dir .\artifacts\dev-profile
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1 -SkipInstall
```

源码运行时若不指定数据路径，程序默认使用 `%LOCALAPPDATA%\OopzTTS`。构建脚本会输出新的程序目录。公开发布请阅读 [构建与验收](RELEASING.md)，切勿把私人迁移工具的输出用作公开附件。

[参与开发](CONTRIBUTING.md)　/　[反馈问题](https://github.com/Cal1en/OopzTTS/issues/new/choose)　/　[安全反馈](SECURITY.md)

<img src="assets/sections/08.svg" width="100%" alt="08 版权与声明 · Legal information">

© 2026 Cal1en　·　[MITNC-1.0 · MIT + NO CLAUDE](LICENSE)　/　[第三方许可](THIRD_PARTY_NOTICES.md)　/　[隐私说明](PRIVACY.md)　/　[使用及权利说明](DISCLAIMER.md)

项目自有代码和文档采用 [MITNC-1.0](LICENSE)。许可排除 Anthropic 及条款界定的相关方。其他使用者遵守条款即可商用，分发时须保留版权、许可声明及第 2 节的限制。第三方组件沿用各自许可。

OopzTTS 是独立开发的第三方工具。在线合成会将待朗读文本发送至 Microsoft 的语音服务，在线搜索会把关键词发送至 Myinstants。需要避免发送文字时，请选用已安装的本地语音。联网服务可用性由各提供方决定。

<img src="assets/sections/09.svg" width="100%" alt="09 特别鸣谢 · Credits">

感谢 [Qt for Python](https://doc.qt.io/qtforpython-6/)、[FFmpeg](https://ffmpeg.org/)、[edge-tts](https://github.com/rany2/edge-tts)、[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)、[Kokoro](https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh) 和 [Myinstants](https://www.myinstants.com/)。

页面排版灵感来自[《明日方舟》官网](https://ak.hypergryph.com/)。
