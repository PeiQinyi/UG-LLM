# UG-LLM

从 UG / Siemens NX 教程中提取带时间码的语音、界面文字、参数变化和操作讲解。浏览器审核台可同时回放视频、对照原帧和语音、审核候选并导出已确认的记录。

## 打开审核台

在安装了 Python 3.12 或 3.13 的 macOS 或 Linux 上，从项目根目录执行以下命令。macOS 也可以双击 `启动审核.command`。

```sh
./ug serve
```

[打开本机审核台](http://127.0.0.1:8765/) · [全文转写](http://127.0.0.1:8765/#asr) · [采集模板](http://127.0.0.1:8765/#template/01)

将自己的 MP4 放进 `inputs/`。导入采集模板时，在启动服务前设置 `UG_TEMPLATE_PATH`，或者将名为 `大模型数据采集模板_v6.xlsx` 的文件放在项目根目录。模板可在网页内只读预览。

可以用 uv 建立本机环境，安装媒体解码和可选的素材下载依赖。`./ug` 会优先使用这个环境。

```sh
uv venv --python 3.13 .cache/download-venv
uv pip install --python .cache/download-venv/bin/python -r requirements/local.txt
```

## 配置工作节点

在自己的 Linux NVIDIA GPU 节点克隆本仓库，安装 FFmpeg、uv、curl、rsync 和 flock。在该节点执行 `./scripts/bootstrap.sh` 安装依赖和校验模型权重。下载需要代理时可在节点上设置 `HTTPS_PROXY` 和 `HTTP_PROXY`。Hugging Face 请求可从节点环境读取可选的 `HF_TOKEN`。

在本机终端设置 SSH 目标和远端仓库的绝对路径，再执行批处理。

```sh
export UG_REMOTE_HOST=your-ssh-alias
export UG_REMOTE_ROOT=/srv/ug-llm
./ug run inputs/lesson01.mp4
```

| 环境变量 | 用途 | 默认值 |
| --- | --- | --- |
| `UG_REMOTE_HOST` | SSH 别名或 `user@host` | 运行提取时必填 |
| `UG_REMOTE_ROOT` | 远端仓库绝对路径 | 运行提取时必填 |
| `UG_REMOTE_GPU` | 远端 CUDA 设备 | `0` |
| `UG_OCR_WORKERS` | OCR 进程数 | `6` |
| `UG_ASR_BATCH` | ASR 批大小 | `16` |
| `UG_ASR_MEMORY_FRACTION` | ASR 显存比例 | `0.16` |
| `UG_TEMPLATE_PATH` | 本机采集模板路径 | 项目根目录的模板文件名 |

已有部署也可以使用本机的 `config/remote.json`。环境变量优先，本机配置文件由 Git 忽略。SSH 认证使用本机的 SSH 配置。通过网页启动任务时，从已设置环境变量的终端运行 `./ug serve`。

提取任务同步 Python 代码、指定的处理配置和选中的视频。默认取回转写、索引和证据帧，并按原视频在本机重建其余帧。使用 `--full` 可取回全部原始帧和 WAV。任务状态见 `./ug status`，批处理日志在本机 `logs/run.log`。

## 提取和审核

- 以视频时间戳采样，分区识别工具栏、导航树、参数面板和字幕。
- 使用 Qwen3-ASR 转写音轨，调用 ForcedAligner 生成词级和句级时间。
- 将稳定的 OCR 读数融合成参数变化和窗口候选，匹配附近讲解，再由 MinerU 复读采样证据。
- 在本机审核台或 CLI 中核对原帧、原声和文本。已确认的结果支持 JSONL 导出，历史记录保存在本机 SQLite。

```sh
./ug status
./ug search lesson01 每刀切削深度 --zone panel
./ug list lesson01 --kind change --state pending
./ug export lesson01
.cache/download-venv/bin/python -B -m unittest discover -s tests -v
```

需要检查 OCR 读数首次出现与可以稳定报告的时间差时，可对已处理视频运行 `python3 -B -m scripts.stream_changes lesson01`。该脚本重放已有观察数据。
