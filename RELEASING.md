# 构建与验收

公开分发与私人迁移使用独立的流程。请始终从干净的检出目录构建，使用受信任的 Python 3.13 x64 环境。运行前参考 [README](README.md) 准备依赖和音频处理工具。

## 公开包

1. 核对版本号、说明和 `third_party/licenses` 中的许可文件。确认独立 FFmpeg 及 Qt 自带多媒体组件的对应源码可获得。
2. 运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1`。如已有本地安装，使用脚本最后输出的新构建目录。不要在打包前运行这个目录的程序。
3. 执行测试，特别核对音频解码、响度处理、MP4 提取以及停止和快捷键。测试数据使用临时合成样本。
4. 运行以下命令。工具只接受已审核的文件列表，拒绝个人配置目录、音效、缓存、模型、日志、链接及未列出的文件，并对 ZIP 内每个文件执行 SHA-256 回读校验。变更依赖时需重新人工核对 `tools/windows-files.txt`，不要直接用本机安装目录更新它。
5. 单独解压到测试目录，在该副本验证首次启动、空音效库、静音播放、导入、快捷键和迁移。不要将副本再次压缩发布。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
.\.venv\Scripts\python.exe tools\public_zip.py dist\OopzTTS releases\OopzTTS-v0.1.1-Windows-x64.zip
```

## 发布前

- 审查提交列表、截图、许可文本、二进制内的调试路径以及独立源码附件。校验下载包与源码附件，生成 SHA256SUMS.txt。
- 确保版本标签精确指向已测试的提交。在 GitHub Release 草稿中附加程序、对应源码及校验文件。发布后通过公开 URL 重新下载验证。
- 请勿上传个人资料、构建日志、测试报告或完整工作目录。脚本的文件名检查不能代替内容复核。

## 私人迁移

`export_portable.py` 和 `archive_portable.py` 仅用于自己的设备迁移。它们会保留个人设置、发言、音效库及缓存。迁移包及其验证报告均不得作为公开附件。
