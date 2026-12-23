# UG-LLM

从 UG / Siemens NX 教程中提取带时间码的语音、界面文字、参数变化和操作讲解。浏览器审核台可同时回放视频、对照原帧和语音、审核候选并导出已确认的记录。

## 视频采集与资源库

学生可以提交公开视频链接或上传视频文件，姓名选填，无需注册。老师在登记电脑上检查重复视频、标记清晰度、管理入库并发起提取。完整操作见[使用说明](使用说明.txt)。

### Windows 快速试用

1. 安装 64 位 Python 3.12 或 3.13，确保命令行可运行 `python -m pip --version`。
2. 双击 `启动本机测试.cmd`。首次启动会将 [登记和解码依赖](requirements/registry.txt) 安装到项目的 `.cache/`，需要联网。若没有系统 FFmpeg，会使用 imageio-ffmpeg 提供的版本。
3. 打开[登记页](http://127.0.0.1:8766/)，提交一条链接或上传有权使用的视频，在「查重结果」查看进度。打开[视频资源库](http://127.0.0.1:8766/library)查看视频编号和入库状态。
4. 视频就绪后，点击「处理管线」进入[知识审核台](http://127.0.0.1:8765/)，勾选视频并提取关键帧。完整 OCR、ASR 和知识提取需要配置 GPU 工作节点。
5. 双击 `停止本机测试.cmd` 退出。试用数据独立存放在 `测试记录/`。如需班级采集，退出试用后再运行 `启动班级登记.cmd`。

离线使用时，在相同系统和 Python 版本的联网电脑上执行 `python -m pip download --only-binary=:all: -r requirements/registry.txt -d wheels`，将生成的 `wheels/` 放到项目根目录再启动。

### macOS / Linux 和班级采集

在项目根目录准备 Python 3.12 或 3.13 环境，运行以下命令启动仅本机可访问的登记服务。

```sh
python3 -m venv .cache/download-venv
.cache/download-venv/bin/python -m pip install -r requirements/registry.txt
.cache/download-venv/bin/python -m ugvideo.start_registry
```

需要班级采集时，启动命令末尾加 `--lan`，把窗口显示的局域网地址发给学生。只有可信局域网内的设备应能访问登记端口。服务使用 HTTP，未提供公网身份认证。老师通过登记电脑的 `127.0.0.1` 访问[对比审核](http://127.0.0.1:8766/review)和资源库。另开终端在同一项目目录运行 `./ug serve` 可启动知识审核台。

### 查重与提取

| 阶段 | 处理方式 |
| --- | --- |
| 链接与标题 | 同一规范化链接只登记一次。不同链接的有效标题相同且时长相差不超过 1 秒时先判重，同一 BV 的不同分集继续检查。 |
| 流式查重 | 优先下载可读的最高清晰度。按新视频播放时长核对开头 30%，与已有视频开头的画面变化和声音持续一致时停止下载。实际读取字节数受码率和分片影响。 |
| 完整比对 | 未提前命中时继续使用同一份下载。无法流式解码或时长未知时先读取完整视频。全片音画匹配达到 80% 且依据充分时排除，疑似局部重复交给老师审核。 |
| 人工处理 | 共用长片头可能误判。提前判重可在「已排除」点「精细复查」核对全片，所有判重记录均可点「仍然入库」。提前停止后需要重新获取完整视频。 |
| 原项目对接 | 有效视频按编号保存为 `inputs/<编号>.mp4`。审核和导出沿用原时间轴，部分重复时跳过已标记区间内的候选。移到回收站可恢复，原片仍保留。 |

视频无法公开读取时可在原记录上传文件补查。网络视频和上传文件各限 2 GB，自动核验时长上限 2 小时。平台登录限制、地区限制和格式差异可能影响读取。

正式登记库为 `outputs/registry.sqlite3`，知识审核库为 `outputs/reviews.sqlite3`。迁移前停止服务，备份 `inputs/`、`outputs/` 和本机配置。不要提交登记记录、姓名、媒体、缓存或私有配置。原有直接放入 `inputs/` 的工作方式仍可使用。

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
