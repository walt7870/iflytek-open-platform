# 项目记忆：语音服务平台

## 沟通与变更边界

- 使用中文沟通；关键协议、鉴权、音频处理代码说明“为什么”。
- 修改前先检查 `git status -sb`，已有改动均视为用户成果，不回退、不覆盖、不顺手提交。
- 新功能和缺陷修复采用聚焦测试先行；配置、文档变更至少做结构校验、敏感信息扫描和 `git diff --check`。
- 未经明确授权不要部署或运行 `dep.sh`。发布到公开仓库必须使用无历史的脱敏快照，因为旧历史曾跟踪 `.env`。

## 当前架构

- `server/app.py` 是 Flask、Flask-SocketIO、Blueprint 和页面路由的装配入口；业务前缀固定为 `/kfpt`，Socket.IO path 固定为 `/kfpt/socket.io`。
- 在线能力位于 `server/online/`，私有化能力位于 `server/private/`；共享配置入口是 `server/config.py`。
- 实际部署前端是 `templates/` 与 `kfptss/`。`templates/index.html` 负责首页导航、iframe 缓存和 hash 路由。
- `front/` 是被忽略的过渡工作区，不能作为部署功能的唯一实现位置。
- `server/realtime_ws_server.py` 的独立 `:8765` 服务只在直接运行 `server/app.py` 时启动；gunicorn/Docker 导入应用时不会启动，生产能力优先接 Flask-SocketIO。
- 当前 Socket.IO 同时允许 polling 与 WebSocket，并允许升级。旧文档中的 websocket-only 结论已失效，不要在单项需求中全局切换传输策略。

## 新增或修改语音能力

1. 先确认该产品自己的 endpoint、签名算法、首/中/末帧、音频编码、结束语义、返回结构和错误码；不同讯飞产品不能直接复用鉴权。
2. 在线能力通常新增 `server/online/<capability>.py`，将 Blueprint、上游客户端、解析逻辑与 `init_socketio_events()` 分离。
3. Socket.IO 事件使用能力前缀；会话按 `request.sid` 隔离，结果发往 `room=sid`，重复 start 先清理旧连接，stop/disconnect 必须释放上游资源。
4. 在 `server/app.py` 注册 Blueprint 和事件初始化函数；再更新 `templates/online/`、`kfptss/`、`templates/index.html` 的导航、iframe 与 hash 映射。
5. 音频默认约定是 16 kHz、单声道、16-bit PCM；如产品要求 Opus、MP3 或其他格式，以协议与现有测试为准并记录转换边界。
6. 新增环境变量时更新 `.env.example`，只提交变量名、空值或公开默认值。

## 安全边界

- `.env`、`.env.*`（示例文件除外）、证书、token、签名 URL、私网地址、部署主机、录音、日志、抓包、本地 IDE/代理设置、构建产物不得进入公开仓库。
- 浏览器默认不接触服务端密钥；配置状态接口只返回 `configured/ready` 布尔值，不返回凭证、签名或带鉴权查询串的 URL。
- 客户端可覆盖上游地址时按 SSRF 输入处理：生产环境应禁用，调试模式至少限制 `wss` 与可信主机。
- 不要把完整识别文本、音频、请求体或上游鉴权错误写入日志。
- `server/tests/test_all_config.py`、`test_config.py`、`test_new_config.py` 可能输出配置或 URL，不作为公开发布前的安全验收命令。

## 验证入口

- Python 聚焦测试：`PYTHONDONTWRITEBYTECODE=1 conda run -n arm_env python -m unittest server.tests.test_<name> -v`
- JavaScript 聚焦测试：`node --test server/tests/test_<name>.js`
- 编译检查：`PYTHONDONTWRITEBYTECODE=1 conda run -n arm_env python -m compileall -q server`
- 差异检查：`git diff --check`，并逐项审阅最终发布树。
- UI 需验证实际 `/kfpt/...` 路由、hash/iframe、桌面与 390px 视口；麦克风仅在 HTTPS 或 localhost 下验证。
- 单元测试不等于真实上游、浏览器、Docker、设备或部署验证，只报告实际完成的证据层级。

## 默认不提交

`.env`、`.claude/`、`.playwright-mcp/`、`.superpowers/`、`.trae/`、`front/`、`mobile/`（除非需求明确）、`node_modules/`、虚拟环境、`__pycache__/`、`build/`、`dist/`、日志、压缩包、音频和临时上传。
