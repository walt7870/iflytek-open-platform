# 语音服务平台 (speech_service)

基于讯飞开放平台 / 私有化引擎的一站式语音能力演示与调试平台。后端用 Flask + Flask-SocketIO 把 WebSocket 类语音接口统一封装成 HTTP / Socket.IO 给前端调用，前端通过 `templates/index.html` 一个壳页面把所有能力以 iframe 子页装进同一个工作台。

> 本 README 关注「整个项目长什么样」「怎么跑起来」「代码怎么对应能力」。
> 实现细节请直接看对应模块和 [doc/](doc/)。
> `front/` 目录是另一条前端重写路线的过渡产物，**不在本文档范围内**。

---

## 1. 一图看懂

```
浏览器
  │  HTTP / Socket.IO (path=/kfpt/socket.io)
  ▼
Flask app  ── server/app.py ──┐
  ├─ Blueprints (HTTP 路由)    │       讯飞云端 (RTASR / IAT / TTS / Spark…)
  ├─ Socket.IO events          │  ws ▲
  └─ 独立 WebSocket Server :8765─┐    │
                                 ▼    │
                  各能力模块 ────────►│  私有化引擎 (多语种 / 方言 / ASRC / AST / pri-iat / pri-tts)
                  (server/online + server/private)
```

- 一个 Flask 进程同时承载所有 HTTP 路由、Socket.IO 事件和静态资源。
- `app.py` 启动时还会另起一个线程跑 [server/realtime_ws_server.py](server/realtime_ws_server.py) 监听 `:8765`，给纯 WebSocket 形态的实时转写客户端用。
- 业务前缀统一是 `/kfpt`：主页是 `/kfpt/`，Socket.IO 走 `/kfpt/socket.io`，静态资源走 `/kfpt/<path>`。

---

## 2. 目录结构

```
speech_service/
├── server/                    后端代码
│   ├── app.py                 ★ 入口：注册蓝图、挂 Socket.IO、启 WS 服务
│   ├── config.py              ★ 统一读 .env，给出 service_url / credentials
│   ├── realtime_ws_server.py  独立 :8765 WebSocket 服务器
│   ├── audio_converter.py     pydub 包装：任意格式 → 16k/单声道/16bit PCM
│   ├── language_detection.py  多语种识别蓝图（独立于 online/private）
│   ├── online/                在线能力（走讯飞公网）
│   ├── private/               私有化引擎能力（走内网/本地引擎）
│   ├── tools/                 识别对比小工具
│   ├── script/                HTK HResults 等离线对比脚本（C 工具）
│   └── tests/                 mock server + 配置自测
├── templates/                 Jinja 模板
│   ├── index.html             ★ 壳页面：主页签 + 子页签 + iframe 路由
│   ├── online/*.html          每个在线能力一个子页
│   ├── private/*.html         每个私有化能力一个子页
│   └── tools/compare.html     识别对比页面
├── kfptss/                    静态资源（bootstrap / jquery / socket.io 等）
│                              通过 static_url_path='/kfpt' 暴露
├── doc/                       讯飞接口文档与官方 demo（重要参考资料）
├── debug/, build/, dist/      调试与打包产物
├── .env.example               可提交的无密钥配置模板
├── .env                       ★ 本地凭证 + 服务地址（不进 git）
├── requirements.txt
├── Dockerfile, build.sh       Docker 镜像构建
├── start.sh, dep.sh           本机/服务器启动脚本（gunicorn + eventlet）
├── kfpt_flask_server.spec, server.spec, pack.sh, runPkg.sh
│                              PyInstaller 打包相关
└── front/                     ⚠️ 过渡产物，忽略
```

---

## 3. 能力清单

平台首页 `templates/index.html` 把能力分成三个主页签，每个能力都有：HTTP 蓝图（在 [server/app.py](server/app.py) 的 `register_blueprint` 里） + 一个模板页面。

### 3.1 在线能力（`server/online/`）

| 入口路径 | 模板 | 后端模块 | 说明 |
|---|---|---|---|
| `/kfpt/iat` | [templates/online/iat.html](templates/online/iat.html) | [iat_transcription.py](server/online/iat_transcription.py) | 在线语音听写：标准版 / 中英大模型 / 多语种大模型 三合一 |
| `/kfpt/synthesis`, `/synthesis/basic` | [templates/online/synthesis.html](templates/online/synthesis.html), [synthesis_basic.html](templates/online/synthesis_basic.html) | [speech_synthesis.py](server/online/speech_synthesis.py) | 在线语音合成 |
| `/kfpt/super_smart_tts` | [templates/online/super_smart_tts.html](templates/online/super_smart_tts.html) | [super_smart_tts.py](server/online/super_smart_tts.py) | 超拟人合成 |
| （内嵌于合成页签） | [templates/online/voice_clone.html](templates/online/voice_clone.html) | [voice_clone.py](server/online/voice_clone.py) | 一句话复刻（多风格） |
| `/kfpt/realtime` | [templates/online/realtime.html](templates/online/realtime.html) | [realtime_transcription.py](server/online/realtime_transcription.py) | 实时转写（标准 RTASR） |
| `/kfpt/rtasr_llm` | [templates/online/rtasr_llm.html](templates/online/rtasr_llm.html) | [rtasr_llm_transcription.py](server/online/rtasr_llm_transcription.py) | 实时转写（大模型版） |
| `/kfpt/dialect` | [templates/online/dialect.html](templates/online/dialect.html) | [dialect_transcription.py](server/online/dialect_transcription.py) | 多方言转写 |
| `/kfpt/file_transcription` | [templates/online/file_transcription.html](templates/online/file_transcription.html) | [file_transcription.py](server/online/file_transcription.py) | 录音文件转写（RAASR） |
| `/kfpt/voiceprint` | [templates/online/voiceprint.html](templates/online/voiceprint.html) | [voiceprint.py](server/online/voiceprint.py) | 声纹库、人员注册、1:1 验证与 1:N 检索 |
| `/kfpt/fast-interaction` | [templates/online/fast_interaction.html](templates/online/fast_interaction.html) | [fast_interaction.py](server/online/fast_interaction.py) | 极速交互（A/V 多模） |
| `/kfpt/comprehensive-interaction` | [templates/online/comprehensive_interaction.html](templates/online/comprehensive_interaction.html) | [comprehensive_interaction.py](server/online/comprehensive_interaction.py) | 综合体验（IAT → LLM → TTS） |
| `/kfpt/image-understanding` | [templates/online/image_understanding.html](templates/online/image_understanding.html) | （走 [app.py](server/app.py) 内置接口 + Spark） | 图片理解 |
| `/kfpt/language_detection` | [templates/language_detection.html](templates/language_detection.html) | [language_detection.py](server/language_detection.py) | 多语种识别 |

### 3.2 私有化引擎能力（`server/private/`）

| 入口路径 | 模板 | 后端模块 | 说明 |
|---|---|---|---|
| `/kfpt/multilingual` | [private/multilingual.html](templates/private/multilingual.html) | [multilingual_transcription.py](server/private/multilingual_transcription.py) | 多语种实时转写 |
| `/kfpt/local-dialect` | [private/local_dialect.html](templates/private/local_dialect.html) | [local_dialect_transcription.py](server/private/local_dialect_transcription.py) | 本地多方言实时转写 |
| `/kfpt/asrc-transcription` | [private/asrc_transcription.html](templates/private/asrc_transcription.html) | [asrc_transcription.py](server/private/asrc_transcription.py) | ASRC 非实时转写（音频文件） |
| `/kfpt/realtime-ast` | [private/realtime_ast.html](templates/private/realtime_ast.html) | [realtime_ast.py](server/private/realtime_ast.py) | 私有化实时转写（AST v3） |
| `/kfpt/pri-iat` | [private/pri_iat.html](templates/private/pri_iat.html) | [pri_iat_transcription.py](server/private/pri_iat_transcription.py) | 私有化语音听写 |
| `/kfpt/pri-tts` | [private/pri_tts.html](templates/private/pri_tts.html) | [pri_tts.py](server/private/pri_tts.py) | 私有化语音合成（HTTP/WS/gRPC） |
| `/kfpt/speaker-enrollment` | [private/speaker_enrollment.html](templates/private/speaker_enrollment.html) | [speaker_enrollment.py](server/private/speaker_enrollment.py) | 声纹注册 |

私有化模块还会用到 [private/audio_encoder.py](server/private/audio_encoder.py)（Opus / Speex 编解码，可选依赖）。

### 3.3 工具

| 入口路径 | 后端模块 | 说明 |
|---|---|---|
| `/kfpt/tools/compare` | [tools/compare_service.py](server/tools/compare_service.py) | 识别结果对比，调用 [server/script/](server/script/) 里 HTK 的 `HResults` 算字错率 |

### 3.4 各能力使用说明

页面内不再放使用提示，统一集中在这里。

- **综合体验** `/kfpt/comprehensive-interaction`：持续监听并按 VAD 自动断句，服务端依次完成 IAT、MaaS 大模型和分句 TTS；支持文字输入、回声门控、打断词和链路诊断。非敏感参数保存在浏览器，密钥不会返回前端。麦克风仅能在 HTTPS 或 `localhost`/`127.0.0.1` 下采集。
- **声纹识别实验台** `/kfpt/voiceprint`：使用单个可配置测试声纹库完成建库、人员注册/更新/删除、1:1 验证和 1:N 检索。浏览器通过 WebCodecs 把音频编码为 16 kHz 单声道 MSC Opus-WB（24 kbit/s）后上传；服务端解码为 PCM，再通过 FFmpeg/libmp3lame 转成 ISV 要求的 MP3。页面的「链路诊断」显示真实格式大小、压缩率、分段耗时及 WAV/Opus/LAME 文件。WebCodecs 需要最新版 Chrome 或 Edge，麦克风需要 HTTPS 或 `localhost`。
- **实时转写（大模型版）** `/kfpt/rtasr_llm`：支持「麦克风录音」和「音频文件上传」两种方式。点击开始识别即体验。鉴权使用本页填写的或 `.env` 中的专用 `RTASR_LLM_APP_ID` / `RTASR_LLM_ACCESS_KEY_ID` / `RTASR_LLM_ACCESS_KEY_SECRET`；本页不填则用服务端 `.env` 默认值。首次使用麦克风时浏览器会请求权限，需点击「允许」，且仅在 HTTPS 或 `localhost`/`127.0.0.1` 下可采集麦克风。
- **多方言转写** `/kfpt/dialect`：通过 WebSocket 进行实时方言转写。
  - 热词：可提高特定词汇识别准确率，每行一个，最多 200 个词，单个词最多 20 个字符。
  - 替换词：支持全局替换，每行一个，用冒号 `:` 分隔，冒号前是被替换词，冒号后是替换词。
- **录音文件转写（标准版）** `/kfpt/file_transcription` → 标准子页：选择音频文件后点击开始转写。鉴权可从首页「全局 API 配置」读取 `APP ID` 与 `API Key/Secret`，未填写时用服务端 `LFASR_*` 默认配置。
- **录音文件转写（大模型版）** `/kfpt/file_transcription` → 大模型子页：使用 `appId + accessKeyId + accessKeySecret` 鉴权，未在页面填写时用服务端 `LFASR_LLM_*` 默认配置。
- **多语种识别** `/kfpt/language_detection`：上传音频文件，自动识别语种。

---

## 4. 配置：`.env`

[server/config.py](server/config.py) 是唯一的配置入口，所有模块通过 `get_service_url(service_type)` / `get_api_credentials(service_type)` 拿值。`.env` 分两块：

**API 凭证**（讯飞开放平台 / Spark / RTASR-LLM 等）

```bash
TRANSCRIBE_APPID=...        # 方言识别
TRANSCRIBE_KEY=...
TRANSCRIBE_SECRET_KEY=...

RTASR_APPID=...             # 实时转写
RTASR_API_KEY=...

TTS_APPID=...               # 语音合成
TTS_KEY=...
TTS_SECRET=...

LFASR_APPID=...             # 录音文件转写 (RAASR)
LFASR_SECRET_KEY=...

SPARK_APP_ID=...            # 极速交互 / 图片理解 / 综合体验 LLM
SPARK_API_KEY=...
SPARK_API_SECRET=...

# 综合体验可选项；不配置时使用代码内默认地址和模型
COMPREHENSIVE_LLM_ENDPOINT=wss://maas-api.cn-huabei-1.xf-yun.com/v1.1/chat
COMPREHENSIVE_LLM_MODELS=xopdeepseekv4flash
COMPREHENSIVE_SUPER_TTS_ENDPOINT=wss://cbm01.cn-huabei-1.xf-yun.com/v1/private/mcd9m97e6

RTASR_LLM_APP_ID=...        # 实时转写大模型版
RTASR_LLM_ACCESS_KEY_ID=...
RTASR_LLM_ACCESS_KEY_SECRET=...

VOICE_CLONE_APPID=...       # 一句话复刻
VOICE_CLONE_KEY=...
VOICE_CLONE_SECRET_KEY=...

VOICEPRINT_APP_ID=...       # 声纹识别 ISV WebAPI
VOICEPRINT_API_KEY=...
VOICEPRINT_API_SECRET=...
```

**服务地址**（每个能力四件套：`HOST/PORT/PATH/PROTOCOL`，详见 `.env`）

```bash
REALTIME_TRANSCRIPTION_HOST=rtasr.xfyun.cn ...
MULTILINGUAL_TRANSCRIPTION_HOST=...   # 私有化内网
DIALECT_TRANSCRIPTION_HOST=...        # 私有化内网
IAT_TRANSCRIPTION_HOST=ws-api.xfyun.cn ...
TTS_HOST=tts-api.xfyun.cn ...
LANGUAGE_DETECTION_HOST=...
PRI_IAT_SERVER_URL=ws://...:9099/createRec
LOCAL_WS_SERVER_HOST=...
LOCAL_WS_SERVER_PORT=...
FLASK_HOST=0.0.0.0
FLASK_PORT=8001
```

> **凭证优先级**（前端发请求时）：页面高级参数 > 首页全局 API 配置 > `.env` 默认值。
> 见 [doc/在线能力改造知识沉淀.md](doc/在线能力改造知识沉淀.md)。

---

## 5. 快速开始

### 5.1 本地开发

```bash
# Python 3.12，建议 conda 环境（项目约定 env 名为 arm_env）
pip install -r requirements.txt

cp .env.example .env
# 编辑 .env 填好凭证；不要提交该文件
python server/app.py --host 0.0.0.0 --port 8001
# 访问 http://localhost:8001/kfpt/
# WebSocket 服务器同时监听 :8765
```

可选项：
- `--debug` 或 `FLASK_DEBUG=true` 打开 Flask debug。
- 涉及私有化 Opus / Speex 编解码时，需安装 `opuslib`、`speexdsp`（`requirements.txt` 末尾有注释提示）。

### 5.2 生产部署（gunicorn + eventlet）

```bash
./start.sh     # 等价：gunicorn -k eventlet -w 1 -b 0.0.0.0:3000 server.app:app
```

注意：eventlet 模式必须在所有导入前 monkey patch（`server/app.py` 第 10 行已处理）。

### 5.3 Docker

```bash
./build.sh --platform linux/amd64 --tag latest
docker run -d -p 3000:3000 --env-file .env speech_service:latest-amd64
```

镜像基于 `python:3.12-slim`，已预装 ffmpeg / opus / speexdsp / swig（[Dockerfile](Dockerfile)）。

### 5.4 PyInstaller 打包

```bash
./pack.sh           # macOS / Linux
./pack.bat          # Windows
./runPkg.sh         # 运行打包后的产物
```

---

## 6. 几个关键设计

来自 [doc/在线能力改造知识沉淀.md](doc/在线能力改造知识沉淀.md) 与代码现状：

- **前端不直连讯飞**：所有第三方 WebSocket 鉴权都在后端做，前端只对 Flask 这一层，凭证不出后端。
- **音频统一 16k / 单声道 / 16bit PCM**：[audio_converter.py](server/audio_converter.py) 封装 pydub。注意 raw PCM 不能用 `audio.export(format='raw')`，要先调采样率/声道再写 `audio.raw_data`。
- **Socket.IO 兼容性**：当前默认 `transports=['polling','websocket']` + `allow_upgrades=True`（`server/app.py:113-114`），并把 engineio Payload 上限调到 5000，防止 polling 兜底时溢出；之前为减噪曾切换为 websocket-only，二者可按需切换。
- **大模型 RTASR 注册时机**：[rtasr_llm_transcription.py](server/online/rtasr_llm_transcription.py) 必须先注册 active client 再握手，否则首批回包会早于会话保存而丢失。
- **首页 hash 路由**：`templates/index.html` 维护 hash → 主页签/子页签的映射，并对历史 hash（`#dialect`、`#rtasr-llm`、`#voice-clone`、`#super-smart-tts`）做向后兼容。
- **iframe 缓存**：所有子页面在主页加载时一次性预创建 iframe，切页签只是 CSS `display` 切换，避免重复加载和音频会话被打断。

---

## 7. 常用调试入口

- `/kfpt/api/config?service=<name>` — 看当前生效的凭证是否被识别（不返回值，只返回 `_configured: bool`）。
- `/kfpt/test-protocol` — [templates/test_protocol.html](templates/test_protocol.html) 协议联调页。
- [server/tests/](server/tests/) — `mock_transcription_server.py` 起一个假后端，配 `test_*_config.py` 自测路由是否正确接入。
- [doc/](doc/) — 讯飞官方接口文档与原始 demo 脚本，是排查协议字段差异的第一手资料。

---

## 8. 编码约定

- 中文回答 / 中文注释，尤其是关键节点。
- 函数超过 ~20 行考虑提取，避免多层嵌套，提前返回。
- 命名要自解释，避免单字母 / 缩写。

项目级维护约定与安全边界见 [AGENTS.md](AGENTS.md)，可复用维护流程见
[仓库技能](.agents/skills/maintaining-iflytek-speech-service/SKILL.md)。

---

## 9. 公开发布安全

- 只提交 `.env.example`，不得提交 `.env`、证书、签名 URL、私网地址、部署主机或本地代理配置。
- 旧仓库历史曾跟踪 `.env`；向公开仓库发布时必须使用经过审阅的无历史脱敏快照，不能直接推送旧提交历史。
- 任何曾进入提交历史、源码或日志的凭证都应视为已泄露，并在对应控制台立即轮换；仅从新快照删除不能使旧凭证恢复安全。
- 发布前检查最终 Git 树，而不只检查工作区忽略规则；已跟踪文件不会因为新增 `.gitignore` 自动消失。
- 重构遵循小步走、可回退的原则。
- 本机环境：conda env = `arm_env`，Python 3.12。
