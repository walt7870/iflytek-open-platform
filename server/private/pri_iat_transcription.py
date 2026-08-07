# -*- coding: utf-8 -*-

"""
私有化语音听写模块
提供私有化语音听写功能的API类和路由
"""

import _thread as thread
import base64
import json
import os
import queue
import tempfile
import threading
import time
import uuid
from datetime import datetime

import websocket
from audio_converter import AudioConverter
from dotenv import load_dotenv
from flask import Blueprint, Response, jsonify, render_template, request
from flask_socketio import SocketIO, emit

from .audio_encoder import OggParser, StreamAudioEncoder

# 加载环境变量
load_dotenv()

# 创建蓝图并在模块加载时打印（带 flush，避免缓冲）
pri_iat_bp = Blueprint('pri_iat', __name__)


ENGINE_SESSIONS = {}


class PriIatFileSession:
    """文件转写会话包装类"""
    def __init__(self, ws, thread, session_id):
        self.ws = ws
        self.thread = thread
        self.session_id = session_id
        self.stopped = False

    def stop(self):
        self.stopped = True
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass



class PriIatWebSocket:
    """使用WebSocket进行私有化语音听写的类"""

    STATUS_FIRST_FRAME = 0
    STATUS_CONTINUE_FRAME = 1
    STATUS_LAST_FRAME = 2

    def __init__(self, file_path, server_url, session_params=None):
        # 基本成员（文件路径、服务地址、会话参数、消息队列、会话ID）
        self.file_path = file_path
        self.server_url = server_url
        self.queue = queue.Queue()
        self.session_id = str(uuid.uuid4())
        self.session_params = session_params or {}
        self.ws_connected = False  # WebSocket连接状态
        self.server_end_flag_received = False  # 服务端是否已返回结束标志

        # 默认会话参数（如未提供则补齐）
        default_params = {
            "sid": self.session_id,
            "aue": "raw",
            "rst": "json",
            "rate": "16k",
            "eos": "default",
            "dwa": "default",
            "rse": "utf8",
        }
        for k, v in default_params.items():
            self.session_params.setdefault(k, v)
        # 当服务端返回非 JSON 原始字符串时，构造兼容的最小结构需要一个自增的 sn
        self._fallback_sn = 0

    def _filtered_params(self):
        # 严格参照 iat_ws_demo.py 的参数白名单
        ALLOWED_PARAMS = {'eos', 'bos', 'aue', 'rate', 'rst', 'rse', 'sid', 'hotword', 'dwa'}
        filtered = {}
        for k, v in self.session_params.items():
             if k in ALLOWED_PARAMS and not (v == 'default' and k != 'sid'):
                 filtered[k] = v
        return filtered

    def _process_transcription_result(self, ans_data, end_flag):
        """
        处理结构化识别结果（与 AST 解析风格一致）：
        - 从 ws/cw/w 拼接文本
        - 以返回中的 ls 判断是否最终片段
        返回 (segment_result, sentence)
        """
        try:
            # 非结构化结果（缺少 ws）时，回退为原始字符串
            if not isinstance(ans_data, dict) or "ws" not in ans_data:
                sentence = ans_data if isinstance(ans_data, str) else ""
                return {
                    "text": sentence,
                    "segId": 0,
                    "bg": 0,
                    "ed": 0,
                    "is_final": bool(end_flag),
                }, sentence

            # 拼接 ws/cw/w 得到语句
            sentence = ""
            for ws_item in ans_data.get("ws", []):
                for cw_item in ws_item.get("cw", []):
                    w = cw_item.get("w")
                    if w:
                        sentence += w

            is_final = bool(ans_data.get("ls", False))  # 以 ls 判断最终片段
            segment_result = {
                "text": sentence,
                "segId": ans_data.get("segId", 0),
                "bg": ans_data.get("bg", 0),
                "ed": ans_data.get("ed", 0),
                "is_final": is_final,
            }
            return segment_result, sentence
        except Exception as e:
            # 出错仅打印信息并返回空内容（便于不中断流）
            print(f"解析转写结果错误: {e}", flush=True)
            return {"text": "", "is_final": False, "segId": 0, "bg": 0, "ed": 0}, ""

    # 移除“解析可能为多段 JSON 的 ansStr”逻辑：只接受单个 JSON 或回退为原始字符串

    def _on_message(self, ws, message):
        """处理服务端返回消息，拆出错误/中间/最终结果，推送到队列"""
        print("[私有化IAT] 原始服务端消息: ", {message}, flush=True)
        try:
            try:
                preview = message if isinstance(message, str) else str(message)
                print("[私有化IAT] 原始服务端消息: ", {preview}, flush=True)
            except Exception:
                pass

            response = json.loads(message)
            result = response.get("result", {})

            ans_str = result.get("ansStr", "")
            end_flag = bool(result.get("endFlag", False))

            # 优先处理结束标志，确保发送线程能及时停止
            if end_flag:
                self.server_end_flag_received = True
                print(f"sid:{self.session_id} 收到服务端 endFlag=True，停止发送数据", flush=True)

            err_code = result.get("errCode", 0)
            if err_code != 0:
                err_str = result.get("errStr", "未知错误")
                # 特殊处理 30021 错误：会话超时，视为正常结束
                if err_code == 30021:
                    print(f"sid:{self.session_id} 会话超时(30021)，视为正常结束", flush=True)
                    # 不返回错误，继续执行后续逻辑（后续会因为 endFlag=True 而发送 None 结束会话）
                else:
                    print(
                        f"sid:{self.session_id} 服务器返回错误: {err_str} (code={err_code})", flush=True)
                    self.queue.put(f"错误: {err_str}")
                    return

            if ans_str:
                # 优先尝试结构化 JSON：直接透传服务端的结构（包含 ws/sn/ls 等）
                try:
                    ans_data = json.loads(ans_str)
                    # 单个对象
                    if isinstance(ans_data, dict):
                        # 日志中打印句子预览
                        _, sentence = self._process_transcription_result(
                            ans_data, end_flag)
                        if sentence:
                            if bool(ans_data.get("ls", False)):
                                print(
                                    f"sid:{self.session_id} 最终片段: {sentence}", flush=True)
                            else:
                                print(
                                    f"sid:{self.session_id} 中间结果: {sentence}", flush=True)
                        self.queue.put(json.dumps(
                            ans_data, ensure_ascii=False))
                    # 如果是数组，则逐个透传
                    elif isinstance(ans_data, list):
                        for item in ans_data:
                            if isinstance(item, dict):
                                _, sentence = self._process_transcription_result(
                                    item, end_flag)
                                if sentence:
                                    if bool(item.get("ls", False)):
                                        print(
                                            f"sid:{self.session_id} 最终片段: {sentence}", flush=True)
                                    else:
                                        print(
                                            f"sid:{self.session_id} 中间结果: {sentence}", flush=True)
                                self.queue.put(json.dumps(
                                    item, ensure_ascii=False))
                except json.JSONDecodeError:
                    # 仅保留：非 JSON 原始字符串，构造最小结构化兼容格式
                    self._fallback_sn += 1
                    fallback_payload = {
                        "sn": self._fallback_sn,
                        "bg": 0,
                        "ed": 0,
                        "ls": bool(end_flag),
                        "ws": [{"bg": 0, "cw": [{"sc": 0.0, "w": ans_str}]}],
                    }
                    self.queue.put(json.dumps(
                        fallback_payload, ensure_ascii=False))
                    if end_flag:
                        print(
                            f"sid:{self.session_id} 最终片段(原始): {ans_str}", flush=True)
                    else:
                        print(
                            f"sid:{self.session_id} 中间结果(原始): {ans_str}", flush=True)

            # 如果服务端标记结束，则发出 None 作为结束信号
            if end_flag:
                print(f"sid:{self.session_id} 识别结束 (endFlag=True)", flush=True)
                self.queue.put(None)
        except Exception as e:
            print(f"sid:{self.session_id} 接收消息解析异常: {e}", flush=True)
            self.queue.put(f"解析错误: {str(e)}")

    def _on_error(self, ws, error):
        print(f"[私有化IAT] WebSocket错误: {error}", flush=True)
        self.queue.put(f"连接错误: {str(error)}")

    def _on_close(self, ws, close_status_code, close_msg):
        print("[私有化IAT] WebSocket连接已关闭", flush=True)
        self.queue.put(None)

    def _on_open(self, ws):
        print("[私有化IAT] WebSocket连接已建立", flush=True)
        self.ws_connected = True

        def run(*args):
            # 等待WebSocket连接建立
            import time
            max_wait_time = 10  # 最大等待10秒
            wait_start = time.time()
            while not self.ws_connected and (time.time() - wait_start) < max_wait_time:
                time.sleep(0.1)

            if not self.ws_connected:
                self.queue.put("错误: WebSocket连接超时")
                return

            # 每帧1600字节，对应16k采样率约50ms
            frame_size = 1600
            # 依据 rate 估算帧间隔（秒）
            rate_str = str(self.session_params.get("rate", "16k")).replace("k", "")
            rate_k = int(rate_str) if rate_str.isdigit() else 16
            min_time = frame_size / (rate_k * 2.0)

            with open(self.file_path, "rb") as fp:
                # 首帧仅发会话参数
                try:
                    print(
                        f"[私有化IAT] WebSocket首帧参数: "
                        f"{json.dumps({'sessionParam': self.session_params}, ensure_ascii=False)}",
                        flush=True,
                    )
                    ws.send(json.dumps({"sessionParam": self._filtered_params()}))
                    time.sleep(0.1)
                except Exception as e:
                    print(f"发送首帧参数失败: {e}", flush=True)
                    self.queue.put(f"错误: 发送会话参数失败 - {e}")
                    return

                # 读取音频文件
                audio_data = fp.read()

                # 判断是否为Ogg格式(Speex/Opus)
                _, ext = os.path.splitext(self.file_path.lower())
                is_ogg = ext in ['.spx', '.speex', '.opus']

                if is_ogg:
                    print(f"[私有化IAT] 检测到Ogg格式音频({ext})，开始解析...", flush=True)
                    parser = OggParser()
                    packets = parser.process(audio_data)

                    # Ogg容器通常包含头信息(Header)和注释(Comment)在前两个包
                    # 引擎通常只需要纯音频帧，因此跳过前两个包
                    if len(packets) >= 2:
                        print(f"[私有化IAT] 跳过Ogg头/注释包 (前2包)，保留纯音频帧", flush=True)
                        packets = packets[2:]

                    total_packets = len(packets)
                    
                    # 估算原始PCM大小 (假设16k采样率, 20ms帧长, 16bit)
                    # 每帧采样点 = 16000 * 0.02 = 320
                    # 每帧字节数 = 320 * 2 = 640
                    estimated_pcm_bytes = total_packets * 640
                    original_file_size = len(audio_data)
                    ratio = estimated_pcm_bytes / original_file_size if original_file_size > 0 else 0
                    
                    print(f"============================================================", flush=True)
                    print(f"[私有化IAT] 音频压缩分析 (文件转写)", flush=True)
                    print(f"文件格式: {ext}", flush=True)
                    print(f"原始文件大小: {original_file_size} 字节", flush=True)
                    print(f"解析数据包数: {total_packets} 个", flush=True)
                    print(f"估算PCM大小:  {estimated_pcm_bytes} 字节", flush=True)
                    print(f"压缩比率:     {ratio:.2f}x", flush=True)
                    print(f"节省空间:     {((estimated_pcm_bytes - original_file_size) / estimated_pcm_bytes * 100):.2f}%" if estimated_pcm_bytes > 0 else "N/A", flush=True)
                    print(f"============================================================", flush=True)
                    
                    if total_packets == 0:
                        ws.send(json.dumps({"samples": "", "endFlag": True}))
                        print("[私有化IAT] 空Ogg文件，发送空末帧", flush=True)
                        return

                    rec_start_time = time.time()
                    # 默认每包20ms
                    packet_duration = 0.02
                    
                    for idx, packet in enumerate(packets):
                        # 检查服务端是否已结束会话
                        if self.server_end_flag_received:
                            print("[私有化IAT] 检测到服务端结束标志，停止发送剩余Ogg数据", flush=True)
                            break

                        is_last = (idx == total_packets - 1)
                        if is_last:
                            last_payload = {
                                "samples": base64.b64encode(packet).decode('utf-8'),
                                "endFlag": True,
                            }
                            ws.send(json.dumps(last_payload), opcode=websocket.ABNF.OPCODE_TEXT)
                            print("[私有化IAT] 发送最后一个数据包", flush=True)
                        else:
                            mid_payload = {"samples": base64.b64encode(packet).decode('utf-8')}
                            ws.send(json.dumps(mid_payload))
                        
                        # 控制发送速率
                        send_time = packet_duration * (idx + 1)
                        cost_time = (time.time() - rec_start_time)
                        if (send_time - cost_time) > 0:
                            time.sleep(send_time - cost_time)
                else:
                    # PCM/WAV 处理逻辑
                    # 检查是否需要编码
                    aue = self.session_params.get('aue', 'raw')
                    encoder = None
                    # 支持 speex, speex-wb, speex_n, opus, opus-wb, opus-swb 等格式
                    if any(x in aue for x in ['speex', 'opus']):
                        try:
                            rate_str = str(self.session_params.get("rate", "16k")).replace("k", "")
                            rate = int(rate_str) * 1000 if rate_str.isdigit() else 16000
                            
                            # 默认参数
                            quality = 7
                            bitrate = 16000
                            
                            # 根据 Opus 模式调整默认码率和采样率
                            if 'opus' in aue:
                                if 'swb' in aue:
                                    # 超宽带建议 >= 32kbps
                                    bitrate = 32000
                                    # 如果采样率低于 24k，建议提升? 但这里以 session_params['rate'] 为准，或者保持 16k
                                    # opus-swb 通常搭配 24k/32k/48k
                                elif 'wb' in aue:
                                    # 宽带 >= 24kbps (默认)
                                    bitrate = 24000
                                else:
                                    # 普通 opus (默认)
                                    bitrate = 16000

                            # 尝试从 level 获取参数 (如果有)
                            if 'level' in self.session_params:
                                try:
                                    val = int(self.session_params['level'])
                                    quality = val
                                    bitrate = val
                                except:
                                    pass
                            
                            fmt = 'speex' if 'speex' in aue else 'opus'
                            # 必须在这里引用 StreamAudioEncoder，因为是在方法内部使用
                            # 假设文件顶部已经 import 了 StreamAudioEncoder
                            encoder = StreamAudioEncoder(format_type=fmt, rate=rate, quality=quality, bitrate=bitrate)
                            print(f"[私有化IAT] 文件上传启用编码: {fmt}, aue={aue}, rate={rate}, bitrate={bitrate}", flush=True)
                        except Exception as e:
                            print(f"[私有化IAT] 编码器初始化失败: {e}", flush=True)
                            self.queue.put(f"错误: 编码器初始化失败 - {e}")
                            return

                    total_frames = (len(audio_data) + frame_size - 1) // frame_size

                    # 空文件：发送空末帧
                    if total_frames == 0:
                        ws.send(json.dumps({"samples": "", "endFlag": True}))
                        print("[私有化IAT] 空音频，发送空末帧", flush=True)
                        return

                    rec_start_time = time.time()

                    for frame_index in range(total_frames):
                        # 检查服务端是否已结束会话
                        if self.server_end_flag_received:
                            print("[私有化IAT] 检测到服务端结束标志，停止发送剩余PCM数据", flush=True)
                            break

                        start_pos = frame_index * frame_size
                        end_pos = min(start_pos + frame_size, len(audio_data))
                        buf = audio_data[start_pos:end_pos]
                        is_last = (frame_index == total_frames - 1)

                        # 如果启用编码器，进行编码
                        if encoder:
                            try:
                                encoded_frames = encoder.encode(buf)
                                if is_last:
                                    remaining = encoder.finish()
                                    if remaining:
                                        encoded_frames.extend(remaining)
                                # 将帧列表合并为字节流发送
                                buf = b''.join(encoded_frames)
                            except Exception as e:
                                print(f"[私有化IAT] 编码失败: {e}", flush=True)
                                self.queue.put(f"错误: 编码失败 - {e}")
                                return

                        if is_last:
                            last_payload = {
                                "samples": base64.b64encode(buf).decode('utf-8'),
                                "endFlag": True,
                            }
                            ws.send(json.dumps(last_payload), opcode=websocket.ABNF.OPCODE_TEXT)
                            print("[私有化IAT] 发送最后一帧音频数据", flush=True)
                        else:
                            mid_payload = {"samples": base64.b64encode(buf).decode('utf-8')}
                            ws.send(json.dumps(mid_payload))

                        # 精确控制发送时序（按秒）
                        send_time = min_time * (frame_index + 1)
                        cost_time = (time.time() - rec_start_time)
                        if (send_time - cost_time) > 0:
                            time.sleep(send_time - cost_time)

        thread.start_new_thread(run, ())

    def transcribe(self):
        try:
            print(f"[私有化IAT] 连接到转写服务: {self.server_url}", flush=True)
            ws = websocket.WebSocketApp(
                self.server_url,
                on_message=self._on_message,
                on_error=self._on_error,
                on_close=self._on_close,
            )
            ws.on_open = self._on_open
            threading.Thread(target=ws.run_forever).start()

            while True:
                result = self.queue.get()
                try:
                    preview = result if isinstance(
                        result, str) else str(result)
                    print(f"[私有化IAT] 队列出队: {preview[:200]}...", flush=True)
                except Exception:
                    pass
                if result is None:
                    print("[私有化IAT] 队列收到结束信号(None)", flush=True)
                    break
                yield result
        except Exception as e:
            print(f"转写过程中出错: {e}", flush=True)
            yield f'错误: {str(e)}'


@pri_iat_bp.route('/api/pri_iat_transcribe', methods=['POST'])
def pri_iat_transcribe():
    """私有化语音听写API接口"""

    # 路由入口打印请求关键信息
    try:
        print("[私有化IAT] 收到转写请求", flush=True)
        print(f"[私有化IAT] 表单字段: keys={list(request.form.keys())}", flush=True)
        print(
            f"[私有化IAT] 上传文件字段: keys={list(request.files.keys())}", flush=True)
    except Exception:
        pass

    if 'audio' not in request.files:
        return jsonify({'error': '没有上传音频文件'}), 400

    audio_file = request.files['audio']
    if audio_file.filename == '':
        return jsonify({'error': '没有选择文件'}), 400

    # 保存上传音频至临时文件
    with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(audio_file.filename)[1]) as tmp:
        audio_file.save(tmp.name)
        input_path = tmp.name
    try:
        file_size = os.path.getsize(input_path)
        print(
            f"[私有化IAT] 上传文件: {audio_file.filename}, 大小: {file_size} 字节, 临时路径: {input_path}", flush=True)
    except Exception:
        pass

    _, ext = os.path.splitext(input_path.lower())
    if ext not in ['.pcm', '.wav', '.spx', '.speex', '.opus']:
        try:
            os.unlink(input_path)
        except Exception:
            pass
        return jsonify({'error': '仅支持 WAV/PCM/Speex/Opus 格式音频'}), 400
    converted_path = input_path
    try:
        print("[私有化IAT] 音频格式校验通过", flush=True)
    except Exception:
        pass

    # 目标服务地址
    server_url = request.form.get('server_url') or os.getenv(
        'PRI_IAT_SERVER_URL', 'ws://localhost:9099/createRec')
    try:
        print(f"[私有化IAT] 目标服务: {server_url}", flush=True)
    except Exception:
        pass

    # 自动推断音频编码参数
    default_aue = 'raw'
    if ext in ['.spx', '.speex']:
        default_aue = 'speex-wb'
    elif ext == '.opus':
        default_aue = 'opus'

    # 会话参数构建
    session_params = {
        "sid": request.form.get('sid', str(uuid.uuid4())),
        "aue": request.form.get('aue', default_aue),
        "rst": request.form.get('rst', 'json'),
        "rate": request.form.get('rate', '16k'),
        "eos": request.form.get('eos', 'default'),
        "dwa": request.form.get('dwa', 'default'),
        "rse": request.form.get('rse', 'utf8'),
    }
    optional_params = [
        'bit', 'denoiseEnable', 'rse', 'wbest', 'wbestonlyper', 'nbest', 'hotword',
        'engine_param', 'pgs_mode', 'openwp', 'domain', 'bos', 'appId', 'bizId',
        'resIdList', 'personal', 'edAptText'
    ]
    for param in optional_params:
        value = request.form.get(param)
        if value:
            session_params[param] = value

    try:
        print(
            f"[私有化IAT] 会话参数: {json.dumps(session_params, ensure_ascii=False)}", flush=True)
    except Exception:
        pass

    # 创建转写器
    transcriber = PriIatWebSocket(converted_path, server_url, session_params)

    def generate():
        """生成器：逐步将转写结果流式返回到客户端"""
        full_text = ''
        try:
            print("[私有化IAT] 开始连接并拉取转写结果...", flush=True)
            for partial in transcriber.transcribe():
                # 错误类字符串（后端通过 self.queue.put 推入）
                if isinstance(partial, str) and (
                    partial.startswith('错误:') or partial.startswith(
                        '连接错误:') or partial.startswith('解析错误:')
                ):
                    try:
                        print(f"[私有化IAT][流] 推送错误行到客户端: {partial}", flush=True)
                    except Exception:
                        pass
                    yield partial + '\n'
                    continue

                # 结构化 JSON：支持两种格式
                # A) 原生 IAT 结果：{sn, bg, ed, ls, ws:[{cw:[{w:...}]}]}
                # B) 兼容旧逻辑：{text, is_final}
                appended = False
                if isinstance(partial, str):
                    try:
                        obj = json.loads(partial)
                        # B) 兼容格式
                        if isinstance(obj, dict) and 'text' in obj:
                            if obj.get('is_final'):
                                full_text += obj.get('text', '')
                            try:
                                print(
                                    f"[私有化IAT][流] 兼容格式透传: {partial[:200]}...", flush=True)
                            except Exception:
                                pass
                            yield partial + '\n'
                            appended = True
                        # A) 原生 IAT 结构
                        elif isinstance(obj, dict) and 'ws' in obj:
                            # 拼接句子文本
                            sentence = ''
                            try:
                                for ws_item in obj.get('ws', []):
                                    for cw_item in ws_item.get('cw', []):
                                        w = cw_item.get('w')
                                        if isinstance(w, str):
                                            sentence += w
                            except Exception:
                                pass
                            if obj.get('ls') is True and sentence:
                                full_text += sentence
                            # 透传原始结构给前端
                            try:
                                print(
                                    f"[私有化IAT][流] 原生结构透传: sn={obj.get('sn')} ls={obj.get('ls')} text预览={sentence[:80]}", flush=True)
                            except Exception:
                                pass
                            yield json.dumps(obj, ensure_ascii=False) + '\n'
                            appended = True
                    except Exception:
                        pass
                if not appended:
                    # 未识别为结构化JSON的行仅透传给前端，不计入最终汇总，避免将中间过程混入最终结果
                    try:
                        preview = str(partial)
                        print(
                            f"[私有化IAT][流] 原样透传: {preview[:200]}...", flush=True)
                    except Exception:
                        pass
                    yield str(partial) + '\n'
        except Exception as e:
            try:
                print(f"[私有化IAT] 生成器异常: {e}", flush=True)
            except Exception:
                pass
            yield f'转写异常: {str(e)}\n'
        finally:
            # 清理临时文件
            try:
                if os.path.exists(input_path):
                    os.unlink(input_path)
                if converted_path != input_path and os.path.exists(converted_path):
                    os.unlink(converted_path)
                print("[私有化IAT] 已清理临时文件，完成收尾", flush=True)
            except Exception as e:
                print(f"清理文件时出错: {e}", flush=True)

    return Response(generate(), mimetype='text/plain')


@pri_iat_bp.route('/api/pri_iat/test-connection', methods=['POST'])
def test_pri_iat_connection():
    """测试私有化语音听写服务连接（占位实现）"""
    try:
        print(f"[私有化IAT] 测试连接请求: {request.json or request.form}", flush=True)
        server_url = request.json.get(
            'server_url') if request.is_json else request.form.get('server_url')
        if not server_url:
            return jsonify({'error': '请提供服务器URL'}), 400
        return jsonify({
            'status': 'success',
            'message': f'私有化语音听写服务连接测试成功: {server_url}',
            'server_url': server_url,
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': f'连接测试失败: {str(e)}'}), 500


@pri_iat_bp.route('/pri-iat')
def pri_iat_page():
    """私有化语音听写页面"""
    return render_template('private/pri_iat.html')


def init_pri_iat_socketio_events(socketio):
    """初始化私有化语音听写的SocketIO事件处理器"""
    
    @socketio.on('join_pri_iat_session')
    def handle_join_pri_iat_session(data):
        session_id = data.get('session_id')
        print(f"[私有化IAT] 收到加入会话请求: {session_id}", flush=True)
        if session_id:
            from flask_socketio import join_room
            join_room(session_id)
            print(f"[私有化IAT] 客户端加入会话房间: {session_id}", flush=True)
            # 发送确认消息给客户端
            emit('pri_iat_room_joined', {'session_id': session_id, 'status': 'joined'})
        else:
            emit('pri_iat_error', {'error': '缺少session_id'})

    @socketio.on('start_pri_iat_transcription')
    def handle_start_pri_iat_transcription(data):
        try:
            session_id = data.get('session_id')
            server_url = data.get('server_url') or (data.get('server_config') or {}).get('server_url')
            session_params = data.get('session_params') or {}
            inline_audio_data = data.get('audio_data')
            inline_file_name = (data.get('file_name') or '').strip()
            inline_mime_type = (data.get('mime_type') or '').strip()
            print(f"[私有化IAT] 收到启动转写请求: session_id={session_id}, server_url={server_url}", flush=True)
            if not session_id:
                emit('pri_iat_error', {'error': '缺少session_id'})
                return
            
            # 确保加入房间
            from flask_socketio import join_room
            join_room(session_id)
            
            if not server_url:
                emit('pri_iat_error', {'error': '缺少服务器地址'}, room=session_id)
                return
            # 文件模式启动不内联音频，统一在连接成功事件后由前端发送
            try:
                print(f"[私有化IAT] 启动实时会话: {session_id}, 目标: {server_url}", flush=True)
            except Exception:
                pass
            
            # 强制将发送给引擎的 sid 设置为 default，以匹配 demo 的行为 (避免引擎因无法识别自定义sid而拒绝服务)
            # session_id (UUID) 仅用于 Socket.IO 路由，不透传给引擎
            if 'sid' in session_params:
                session_params['sid'] = 'default'
            
            sess = PriIatRealtimeSession(server_url, session_id, session_params, socketio)
            ENGINE_SESSIONS[session_id] = sess
            
            # 异步启动会话，避免阻塞 Socket.IO 事件循环
            def start_session_async():
                try:
                    print(f"[私有化IAT] 异步启动会话线程开始: {session_id}", flush=True)
                    sess.start()
                    # start() 内部成功连接后会发送 pri_iat_connected 事件
                    print(f"[私有化IAT] 会话启动流程完成: {session_id}", flush=True)
                    
                    # 处理内联音频（如果有）
                    if inline_audio_data and str(session_id).startswith('file_'):
                        handle_send_pri_iat_audio_file({
                            'session_id': session_id,
                            'audio_data': inline_audio_data,
                            'file_name': inline_file_name,
                            'mime_type': inline_mime_type
                        })
                except Exception as e:
                    print(f"[私有化IAT] 异步启动会话失败: {e}", flush=True)
                    socketio.emit('pri_iat_error', {'error': f'启动转写失败: {str(e)}'}, room=session_id)

            threading.Thread(target=start_session_async, daemon=True).start()

        except Exception as e:
            print(f"[私有化IAT] 会话启动请求处理失败: {e}", flush=True)
            emit('pri_iat_error', {'error': f'启动转写失败: {str(e)}'})

    @socketio.on('send_pri_iat_audio')
    def handle_send_pri_iat_audio(data):
        try:
            session_id = data.get('session_id')
            b64 = data.get('audio_data') or ''
            end_flag = bool(data.get('end_flag', False))
            if not session_id:
                emit('pri_iat_error', {'error': '无效的会话ID'})
                return
            sess = ENGINE_SESSIONS.get(session_id)
            if not sess:
                emit('pri_iat_error', {'error': '会话未建立'}, room=session_id)
                return
            # 允许空数据但携带 end_flag，用于发送“末帧结束标记”
            if not b64 and not end_flag:
                emit('pri_iat_error', {'error': '缺少音频数据'}, room=session_id)
                return
            try:
                audio_bytes = base64.b64decode(b64) if b64 else b''
            except Exception as e:
                emit('pri_iat_error', {'error': f'音频数据解码失败: {str(e)}'}, room=session_id)
                return
            
            # print(f"[私有化IAT] 开始处理实时音频数据，会话ID: {session_id}, 音频数据大小: {len(audio_bytes)} 字节, endFlag={end_flag}", flush=True)
            
            # 按照参考文件的逻辑处理实时音频数据
            # 动态获取采样率，计算对应的50ms帧大小
            rate_param = sess.session_params.get('rate', '16k')
            rate = 16000
            try:
                if isinstance(rate_param, str) and 'k' in rate_param.lower():
                     rate = int(float(rate_param.lower().replace('k', '')) * 1000)
                elif str(rate_param).isdigit():
                    rate = int(rate_param)
                    if rate < 100: # assume kHz if small (e.g. 16)
                        rate *= 1000
            except:
                rate = 16000
            
            # 动态计算帧大小 (50ms)
            frame_size = int(rate * 2 * 0.05)
            
            total_frames = (len(audio_bytes) + frame_size - 1) // frame_size
            if total_frames == 0 and len(audio_bytes) > 0:
                total_frames = 1
            
            # 估算发送时序（参考iat_ws_demo.py）
            min_time = frame_size / (rate * 2.0)  # 每帧的理论时长(秒)
            rec_start_time = time.time()
            
            # 若为空末帧，直接发送 endFlag
            if total_frames == 0 and end_flag:
                ok = sess.send_samples("", True)
                if not ok:
                    # 尝试一次重连再重试
                    try:
                        if hasattr(sess, '_reconnect_ws') and sess._reconnect_ws():
                            ok = sess.send_samples("", True)
                    except Exception:
                        ok = False
                if not ok:
                    emit('pri_iat_error', {'error': '发送末帧失败'}, room=session_id)
                return

            for i in range(total_frames):
                # 检查服务端是否已结束会话
                if getattr(sess, '_ended', False):
                    print(f"[私有化IAT] 检测到服务端结束标志，停止发送剩余实时数据", flush=True)
                    break

                start = i * frame_size
                end = min(start + frame_size, len(audio_bytes))
                chunk = audio_bytes[start:end]
                # 优化：直接传递 bytes 给 send_samples，避免内部再次 base64 解码
                
                # 构建payload (仅用于 send_samples 内部可能需要的元数据，但实际上 send_samples 自己构建)
                # 这里我们直接传 chunk
                
                ok = sess.send_samples(chunk, end_flag and i == total_frames - 1)
                if not ok:
                    # 如果是因为会话结束导致的发送失败，则不再尝试重连
                    if getattr(sess, '_ended', False):
                        print(f"[私有化IAT] 发送失败因会话已结束，停止发送", flush=True)
                        break

                    # 若发送失败（可能引擎断开），尝试重连一次后重试当前片
                    try:
                        if hasattr(sess, '_reconnect_ws') and sess._reconnect_ws():
                            ok = sess.send_samples(chunk, end_flag and i == total_frames - 1)
                    except Exception:
                        ok = False
                if not ok:
                    emit('pri_iat_error', {'error': '发送失败'}, room=session_id)
                    return
                
                # 控制发送时序
                # 实时流场景下，前端已经控制了速率（采集即发），后端直接转发即可，无需再次 sleep
                # 只有当单次收到大量数据（如文件上传）才需要 sleep
                if total_frames > 5: # 简单的启发式判断：单次包包含多帧时才流控
                    send_time = min_time * (i + 1)
                    cost_time = (time.time() - rec_start_time) * 1000
                    if (send_time - cost_time) > 0:
                        time.sleep((send_time - cost_time) / 1000)
            
        except Exception as e:
            print(f"[私有化IAT] 实时音频数据处理失败: {e}", flush=True)
            emit('pri_iat_error', {'error': f'处理音频数据失败: {str(e)}'})

    @socketio.on('send_pri_iat_audio_file')
    def handle_send_pri_iat_audio_file(data):
        encoded_chunks = None
        try:
            session_id = data.get('session_id')
            audio_data = data.get('audio_data') or ''
            file_name = (data.get('file_name') or '').strip()
            mime_type = (data.get('mime_type') or '').strip()
            server_url = (data.get('server_url') or (data.get('server_config') or {}).get('server_url') or '').strip()
            end_flag = bool(data.get('end_flag', False))
            if not session_id:
                emit('pri_iat_error', {'error': '无效的会话ID'})
                return

            # Re-initialization: Check if session exists and stop it
            if session_id in ENGINE_SESSIONS:
                print(f"[私有化IAT] 停止已存在的会话: {session_id}", flush=True)
                try:
                    sess = ENGINE_SESSIONS.pop(session_id)
                    sess.stop()
                except Exception as e:
                    print(f"[私有化IAT] 停止旧会话失败: {e}", flush=True)

            if not server_url:
                emit('pri_iat_error', {'error': '缺少服务器地址'}, room=session_id)
                return
            # 允许空数据但携带 end_flag，用于发送“末帧结束标记”
            if not audio_data and not end_flag:
                emit('pri_iat_error', {'error': '缺少音频数据'}, room=session_id)
                return
            try:
                audio_bytes = base64.b64decode(audio_data) if audio_data else b''
            except Exception as e:
                emit('pri_iat_error', {'error': f'音频数据解码失败: {str(e)}'}, room=session_id)
                return

            print(f"[私有化IAT] 开始处理文件转写，会话ID: {session_id}, 原始大小: {len(audio_bytes)} 字节", flush=True)

            raw_bytes = audio_bytes
            ext = ''
            if file_name and '.' in file_name:
                ext = os.path.splitext(file_name.lower())[1]
            # 仅支持 WAV/PCM，无转换
            if not ext and mime_type:
                mt = mime_type.lower()
                if 'wav' in mt:
                    ext = '.wav'
                elif 'pcm' in mt:
                    ext = '.pcm'
            if ext not in ['.pcm', '.wav']:
                emit('pri_iat_error', {'error': '仅支持 WAV 或 PCM 格式音频，请上传16k单声道WAV/PCM'}, room=session_id)
                return

            # Check if conversion is needed
            aue = data.get('aue', 'raw')
            
            # Use native Python StreamAudioEncoder for file conversion if possible
            # This avoids external ffmpeg dependency if native libs are present
            try:
                # Need a temp file for input
                temp_in_fd, temp_in = tempfile.mkstemp(suffix=ext)
                os.write(temp_in_fd, raw_bytes)
                os.close(temp_in_fd)
                
                print(f"[私有化IAT] 开始处理音频文件: {aue}", flush=True)
                
                # 使用 StreamAudioEncoder 进行内存中转换
                # 1. 读取 PCM 数据
                pcm_data = b''
                # 先尝试用 pydub 读取为 16k mono PCM (确保输入格式正确)
                try:
                    from pydub import AudioSegment
                    if ext == '.pcm':
                        # 对于 raw PCM，必须指定参数
                        audio = AudioSegment.from_file(temp_in, format='raw', frame_rate=16000, channels=1, sample_width=2)
                    else:
                        audio = AudioSegment.from_file(temp_in)
                    
                    audio = audio.set_frame_rate(16000).set_channels(1).set_sample_width(2)
                    pcm_data = audio.raw_data
                except (ImportError, Exception) as e:
                    # pydub 失败或未安装，尝试手动读取
                    print(f"[私有化IAT] pydub读取失败: {e}, 尝试原生读取", flush=True)
                    
                    # Fallback: assume input is already 16k PCM if .pcm
                    if ext == '.pcm':
                        with open(temp_in, 'rb') as f:
                            pcm_data = f.read()
                    elif ext == '.wav':
                        try:
                            import wave
                            with wave.open(temp_in, 'rb') as wf:
                                # 简单校验参数
                                if wf.getnchannels() != 1 or wf.getframerate() != 16000 or wf.getsampwidth() != 2:
                                    print(f"[私有化IAT] 警告: WAV文件参数(ch={wf.getnchannels()}, rate={wf.getframerate()})不是 16k/16bit/mono, 可能会影响识别效果", flush=True)
                                pcm_data = wf.readframes(wf.getnframes())
                        except Exception as e:
                            raise Exception(f"原生读取WAV失败: {e}")
                    else:
                        # 如果 pydub 失败且不是 pcm/wav，尝试使用 AudioConverter 转为 WAV 再读取
                        print(f"[私有化IAT] 尝试使用 AudioConverter 转为 WAV", flush=True)
                        wav_path, err = AudioConverter.convert_to_wav(temp_in)
                        if not err and wav_path:
                            try:
                                import wave
                                with wave.open(wav_path, 'rb') as wf:
                                    pcm_data = wf.readframes(wf.getnframes())
                                try:
                                    if wav_path != temp_in:
                                        os.remove(wav_path)
                                except:
                                    pass
                            except Exception as e:
                                    raise Exception(f"读取转换后的WAV失败: {e}")
                        else:
                            raise Exception(f"不支持的格式且转换失败: {err}")

                
                # 2. 使用 PriIatRealtimeSession 进行发送 (支持断线重连)
                
                try:
                    os.remove(temp_in)
                except:
                    pass

            except Exception as e:
                print(f"[私有化IAT] 读取/转换音频失败: {e}", flush=True)
                emit('pri_iat_error', {'error': f'读取音频失败: {str(e)}'}, room=session_id)
                return

            # 构造会话参数
            rate_val = data.get('rate', '16k')
            if isinstance(rate_val, str) and 'k' in rate_val.lower():
                try:
                    rate_val = str(int(float(rate_val.lower().replace('k', '')) * 1000))
                except:
                    rate_val = '16000'
            
            session_params = {
                'aue': data.get('aue', 'raw'),
                'rst': data.get('rst', 'json'),
                'rate': rate_val,
                'rse': data.get('rse', 'utf8'),
                'eos': data.get('eos', 'default'),
                'dwa': data.get('dwa', 'default'),
                'hotword': data.get('hotword', 'default'),
                'bos': data.get('bos', 'default'),
            }
            
            # 尝试初始化 Session
            realtime_sess = None
            try:
                realtime_sess = PriIatRealtimeSession(server_url, session_id, session_params, socketio)
            except Exception as e:
                print(f"[私有化IAT] 初始化编码会话失败: {e}", flush=True)
                emit('pri_iat_error', {'error': f'初始化转写会话失败: {str(e)}'}, room=session_id)
                return

            # 保存到全局会话列表
            ENGINE_SESSIONS[session_id] = realtime_sess
            
            # 启动连接
            try:
                realtime_sess.start()
            except Exception as e:
                emit('pri_iat_error', {'error': f'连接引擎失败: {str(e)}'}, room=session_id)
                ENGINE_SESSIONS.pop(session_id, None)
                return

            # 发送数据线程
            def _send_audio_loop():
                nonlocal pcm_data
                try:
                    chunk_size = 1280
                    total_len = len(pcm_data)
                    
                    rate_int = 16000
                    try:
                        rate_int = int(rate_val)
                    except:
                        pass
                    
                    min_time = chunk_size / (rate_int * 2.0)
                    rec_start = time.time()
                    
                    segments = (total_len + chunk_size - 1) // chunk_size
                    print(f"[私有化IAT] 开始发送音频数据, 总大小: {total_len}, 分片数: {segments}", flush=True)
                    
                    for idx in range(segments):
                        if realtime_sess._ended or session_id not in ENGINE_SESSIONS:
                             break
                             
                        start = idx * chunk_size
                        end = min(start + chunk_size, total_len)
                        chunk = pcm_data[start:end]
                        is_last = (idx == segments - 1)
                        
                        ok = realtime_sess.send_samples(chunk, end_flag=is_last)
                        if not ok:
                            print(f"[私有化IAT] 发送分片 {idx} 失败, 尝试重连...", flush=True)
                            try:
                                if hasattr(realtime_sess, '_reconnect_ws') and realtime_sess._reconnect_ws():
                                    print(f"[私有化IAT] 重连成功, 重试发送...", flush=True)
                                    ok = realtime_sess.send_samples(chunk, end_flag=is_last)
                                else:
                                    print(f"[私有化IAT] 重连失败", flush=True)
                            except Exception as e:
                                print(f"[私有化IAT] 重连过程异常: {e}", flush=True)
                        
                        if not ok:
                            print(f"[私有化IAT] 放弃分片 {idx}", flush=True)
                            socketio.emit('pri_iat_error', {'error': '连接断开且重连失败'}, room=session_id)
                            break
                        
                        # 流控
                        cost_sec = time.time() - rec_start
                        target_time = min_time * (idx + 1)
                        wait = target_time - cost_sec
                        if wait > 0:
                             time.sleep(wait)
                             
                    print(f"[私有化IAT] 所有音频分片发送完毕", flush=True)
                    
                except Exception as e:
                    print(f"[私有化IAT] 发送循环异常: {e}", flush=True)
                    socketio.emit('pri_iat_error', {'error': f'发送音频异常: {str(e)}'}, room=session_id)
            
            threading.Thread(target=_send_audio_loop).start()
            
        except Exception as e:
            print(f"[私有化IAT] 文件转写处理失败: {e}", flush=True)
            emit('pri_iat_error', {'error': f'处理音频文件失败: {str(e)}'})

    @socketio.on('stop_pri_iat_transcription')
    def handle_stop_pri_iat_transcription(data):
        session_id = data.get('session_id')
        if session_id:
            sess = ENGINE_SESSIONS.pop(session_id, None)
            if sess:
                try:
                    sess.stop()
                except Exception:
                    pass
            emit('pri_iat_final_result', {'session_id': session_id}, room=session_id)
            print(f"[私有化IAT] 停止转写会话: {session_id}", flush=True)

    @socketio.on('disconnect')
    def handle_disconnect():
        try:
            sessions_to_remove = []
            for sid, sess in ENGINE_SESSIONS.items():
                try:
                    sess.stop()
                    sessions_to_remove.append(sid)
                except Exception:
                    pass
            for sid in sessions_to_remove:
                ENGINE_SESSIONS.pop(sid, None)
        except Exception:
            pass


class PriIatRealtimeSession:
        def __init__(self, server_url, session_id, session_params=None, socketio_instance=None):
            self.server_url = server_url
            self.session_id = session_id
            self.session_params = session_params or {}
            self.ws = None
            self.ws_connected = False
            self._lock = threading.Lock()
            self.socketio = socketio_instance  # 保存socketio引用
            self.encoder = None
            self._ended = False
            self._last_text = ""
            self._last_meaningful_text = ""
            self.final_event = threading.Event()
        
            # 处理音频编码配置
            # 前端可能传递 raw, speex, opus
            # 引擎端通常需要 speex-wb, opus, raw
            requested_aue = self.session_params.get('aue', 'raw')
            
            # 获取采样率 (默认为 16000)
            requested_rate_str = self.session_params.get('rate', '16k')
            rate_val = 16000
            try:
                if isinstance(requested_rate_str, str) and 'k' in requested_rate_str.lower():
                     rate_val = int(float(requested_rate_str.lower().replace('k', '')) * 1000)
                elif str(requested_rate_str).isdigit():
                    rate_val = int(requested_rate_str)
            except Exception:
                rate_val = 16000

            # 获取压缩参数 (Quality or Bitrate)
            requested_level = self.session_params.pop('level', '')

            # 初始化编码器
            # 文档参考: 离线私有化/听写/听写开发文档-通用.pdf
            
            # 直接使用前端传递的 aue 参数，不再拼接
            # 前端可选值: raw, speex_7, speex_8, opus_standard
            
            if requested_aue.startswith('speex_'):
                # 官方 Speex 编码 (speex_n)
                # 格式: speex_{quality}
                try:
                    quality_str = requested_aue.split('_')[1]
                    quality = int(quality_str)
                except:
                    quality = 7
                
                try:
                    # audio_encoder.py 中的 StreamAudioEncoder 使用 speexdsp (官方库)
                    self.encoder = StreamAudioEncoder(format_type='speex', rate=rate_val, quality=quality)
                    self.session_params['aue'] = requested_aue
                    self.session_params['rate'] = str(rate_val)
                    param_info = f"Quality={quality}, AUE={self.session_params['aue']}"
                except Exception as e:
                    print(f"[私有化IAT] 严重错误: Speex编码器初始化失败: {e}", flush=True)
                    raise e

            elif requested_aue == 'opus_standard' or requested_aue == 'opus':
                # 官方 Opus 包解码 (opus_standard)
                # 码率配置仅用于后端压缩，不传给引擎
                if rate_val >= 24000:
                    bitrate = 32000
                else:
                    bitrate = 16000
                
                try:
                    # StreamAudioEncoder 使用 opuslib
                    self.encoder = StreamAudioEncoder(format_type='opus', rate=rate_val, bitrate=bitrate)
                    self.session_params['aue'] = 'opus_standard'
                    self.session_params['rate'] = str(rate_val)
                    param_info = f"Bitrate={bitrate} (Internal), AUE={self.session_params['aue']}"
                except Exception as e:
                    print(f"[私有化IAT] 严重错误: Opus编码器初始化失败: {e}", flush=True)
                    raise e
            else:
                # 默认为 raw
                self.encoder = None
                self.session_params['aue'] = 'raw'
                self.session_params['rate'] = str(rate_val)
                param_info = "None"

            if self.encoder:
                print(f"[私有化IAT] 启用音频编码: {requested_aue}, 采样率: {rate_val}, 参数: {param_info}", flush=True)
            else:
                print(f"[私有化IAT] 不启用音频编码 (raw), 采样率: {rate_val}", flush=True)

            default_params = {
                "sid": session_id, # 使用构造时传入的 session_id
                "aue": "raw",
                "rst": "json",
                "rate": "16k",
                "eos": "600000",
                "dwa": "wpgs", # Default to wpgs for streaming intermediate results
                "rse": "utf8",
                "bos": "default",
                "hotword": "default",
            }
            for k, v in default_params.items():
                self.session_params.setdefault(k, v)

            # 强制修正 dwa 参数：如果前端传递了 'default'，则覆盖为 'wpgs' 以开启流式结果
            if self.session_params.get('dwa') == 'default':
                self.session_params['dwa'] = 'wpgs'

        def _filtered_params(self):
            # 不再强制 sid 为 default，允许使用自定义 UUID
            params = self.session_params.copy()
            # params['sid'] = 'default' # 移除强制 default
            
            # 严格参照 iat_ws_demo.py 的参数白名单
            # 仅发送 demo 中定义的参数，避免发送不支持的参数（如 level）导致引擎错误
            ALLOWED_PARAMS = {'eos', 'bos', 'aue', 'rate', 'rst', 'rse', 'sid', 'hotword', 'dwa'}
            
            filtered = {}
            for k, v in params.items():
                # sid 和 dwa 即使是 default 也要发送，确保引擎行为一致
                if k in ALLOWED_PARAMS:
                     if v == 'default' and k not in ['sid', 'dwa']:
                         continue
                     # 引擎要求所有参数值为字符串类型（特别是 eos），否则报错:
                     # json: cannot unmarshal number into Go value of type string
                     filtered[k] = str(v)
            return filtered

        def start(self):
            print(f"[私有化IAT] 正在连接引擎端 WebSocket: {self.server_url}", flush=True)
            try:
                # 使用同步WebSocket连接，参考iat_ws_demo.py
                # 移除超时设置，避免因引擎静默（如等待语音）导致的读取超时断开
                self.ws = websocket.create_connection(self.server_url)
                self.ws_connected = True
                print(f"[私有化IAT] WebSocket 连接已建立: {self.server_url}", flush=True)
                
                # 发送会话参数
                try:
                    filtered_params = self._filtered_params()
                    self.ws.send(json.dumps({"sessionParam": filtered_params}))
                    print(f"[私有化IAT] 会话参数已发送: {filtered_params}", flush=True)
                    
                    # 关键修正：确保参数发送成功后再通知前端连接成功
                    # 避免前端在参数发送前抢跑发送音频导致引擎时序错误(30021)
                    if self.socketio:
                        self.socketio.emit('pri_iat_connected', {'session_id': self.session_id}, room=self.session_id)
                        
                except Exception as e:
                    print(f"[私有化IAT] 发送会话参数失败: {e}", flush=True)
                    self.socketio.emit('pri_iat_error', {
                                  "error": f"发送会话参数失败: {str(e)}"}, room=self.session_id)
                    self.ws_connected = False
                    try:
                        self.ws.close()
                    except:
                        pass
                    return
                
                # 启动接收线程
                def receive_loop():
                    try:
                        while self.ws_connected:
                            try:
                                message = self.ws.recv()
                                if message:
                                    print(f"[私有化IAT] 收到引擎端消息(原始): {message[:500]}", flush=True)
                                    self._handle_engine_message(message)
                            except websocket.WebSocketConnectionClosedException:
                                print(f"[私有化IAT] WebSocket连接已关闭", flush=True)
                                break
                            except Exception as e:
                                print(f"[私有化IAT] 接收消息异常: {e}", flush=True)
                                break
                    except Exception as e:
                        print(f"[私有化IAT] 接收线程异常: {e}", flush=True)
                    finally:
                        self.ws_connected = False
                        try:
                            if self.ws:
                                self.ws.close()
                        except:
                            pass
                        # 通知前端断开
                        if self.socketio:
                            self.socketio.emit('pri_iat_disconnected', {"session_id": self.session_id}, room=self.session_id)
                
                threading.Thread(target=receive_loop, daemon=True).start()
                print(f"[私有化IAT] 接收线程已启动", flush=True)
                
            except Exception as e:
                print(f"[私有化IAT] WebSocket连接失败: {e}", flush=True)
                self.ws_connected = False
                raise e
        
        def _handle_engine_message(self, message):
            print(f"[私有化IAT] 开始处理引擎消息: len={len(message)}", flush=True)
            current_text = ""
            is_final = False
            try:
                response = json.loads(message)
                result = response.get("result", {})

                # 检查错误码
                err_code = result.get("errCode", 0)
                if err_code != 0:
                    err_str = result.get("errStr", "未知错误")
                    print(f"[私有化IAT] 引擎端返回错误: {err_str} (code={err_code})", flush=True)
                    # 30009: malloc inst error:Instpool dont have inst! (引擎资源不足)
                    # 30019, 30021: 引擎其他错误
                    # 10101: 网络错误等
                    # 严重错误需要终止会话，不再重连
                    CRITICAL_ERRORS = (30009, 30019, 30021, 10101)
                    if err_code in CRITICAL_ERRORS or ('session already stop' in str(err_str).lower()) or ('session timeout delete' in str(err_str).lower()):
                        if self.session_id.startswith('file_'):
                            self.ws_connected = False
                            try:
                                if self.ws:
                                    self.ws.close()
                            except Exception:
                                pass
                            self.socketio.emit('pri_iat_error', {"error": err_str}, room=self.session_id)
                            self.socketio.emit('pri_iat_disconnected', {"session_id": self.session_id}, room=self.session_id)
                            try:
                                self.final_event.set()
                            except Exception:
                                pass
                            return
                        else:
                            self.ws_connected = False
                            try:
                                if self.ws:
                                    self.ws.close()
                            except Exception:
                                pass
                            # 发送 pri_iat_error 让前端知道是严重错误
                            self.socketio.emit('pri_iat_error', {"error": f"引擎严重错误: {err_str} (code={err_code})"}, room=self.session_id)
                            self.socketio.emit('pri_iat_disconnected', {"session_id": self.session_id}, room=self.session_id)
                            return
                    else:
                        self.socketio.emit('pri_iat_error', {"error": f"引擎端错误: {err_str}"}, room=self.session_id)
                        return

                # 获取识别结果
                ans_str = result.get("ansStr", "")
                if isinstance(ans_str, bytes):
                    ans_str = ans_str.decode('utf-8', errors='ignore')
                end_flag = bool(result.get("endFlag", False))

                if ans_str:
                    # 优先尝试直接解析 JSON (匹配 iat_ws_demo.py 逻辑)
                    text = ""
                    sn = 0
                    pgs = "apd"
                    rg = [0, 0]
                    is_json_parsed = False
                    try:
                        obj = json.loads(ans_str)
                        is_json_parsed = True
                        if isinstance(obj, dict) and 'ws' in obj:
                            sn = obj.get('sn', 0)
                            pgs = obj.get('pgs', 'apd')
                            rg = obj.get('rg', [0, 0])
                            for ws_item in obj.get('ws', []):
                                if 'cw' in ws_item and isinstance(ws_item['cw'], list):
                                    for cw_item in ws_item['cw']:
                                        if 'w' in cw_item:
                                            text += cw_item['w']
                            is_final = bool(obj.get('ls', False))
                        else:
                            # 可能是兼容格式
                            text = obj.get('text', '') or str(obj)
                            is_final = bool(end_flag)
                    except json.JSONDecodeError:
                        # 解析失败，尝试作为普通字符串处理
                        # iat_ws_demo.py 这里直接打印 error，但我们尝试保留原始内容
                        # 某些旧版本可能返回 Base64 编码的 JSON? 仅在明确失败时尝试
                        try:
                            import base64
                            decoded = base64.b64decode(ans_str, validate=True).decode('utf-8', errors='ignore')
                            # 再次尝试解析 JSON
                            obj = json.loads(decoded)
                            if isinstance(obj, dict) and 'ws' in obj:
                                sn = obj.get('sn', 0)
                                pgs = obj.get('pgs', 'apd')
                                rg = obj.get('rg', [0, 0])
                                for ws_item in obj.get('ws', []):
                                    if 'cw' in ws_item and isinstance(ws_item['cw'], list):
                                        for cw_item in ws_item['cw']:
                                            if 'w' in cw_item:
                                                text += cw_item['w']
                                is_final = bool(obj.get('ls', False))
                            else:
                                text = decoded
                                is_final = bool(end_flag)
                        except Exception:
                            # 彻底失败，当作普通文本
                            text = ans_str
                            is_final = bool(end_flag)

                    current_text = text
                    # if isinstance(text, str) and text.strip():
                    #     self._last_text = text.strip()
                    #     if text.strip() != '。':
                    #         self._last_meaningful_text = text.strip()
                    # print(f"[私有化IAT] 识别文本: '{text}', ls={is_final}, endFlag={end_flag}, sn={sn}, pgs={pgs}, rg={rg}", flush=True)
                    self.socketio.emit('pri_iat_segment_result', {"result": {"text": text, "is_final": is_final, "sn": sn, "pgs": pgs, "rg": rg}, "session_id": self.session_id}, room=self.session_id)

                # 收到结束标记，发送最终结果
                if end_flag:
                    final_text = self._last_meaningful_text or self._last_text or current_text.strip() or ""
                    print(f"[私有化IAT] 转写结束，最终文本: '{final_text}'", flush=True)
                    self.socketio.emit('pri_iat_final_result', {"session_id": self.session_id, "full_text": final_text, "segments": []}, room=self.session_id)
                    self._ended = True
                    try:
                        self.final_event.set()
                    except Exception:
                        pass

            except Exception as e:
                print(f"[私有化IAT] 消息处理异常: {e}", flush=True)
                self.socketio.emit('pri_iat_error', {"error": f"消息处理错误: {str(e)}"}, room=self.session_id)

        def send_samples(self, audio_data, end_flag=False):
            """
            发送音频数据。
            :param audio_data: 音频数据，可以是 bytes (PCM) 或 str (Base64)
            :param end_flag: 是否为最后一帧
            """
            with self._lock:
                if self._ended:
                    print(f"[私有化IAT] 忽略发送数据: 会话已结束", flush=True)
                    return False
                
                if not self.ws or not self.ws_connected:
                    print(f"[私有化IAT] 发送失败: WebSocket未连接", flush=True)
                    return False
                
                # 如果启用编码器，进行音频转换
                if self.encoder:
                    try:
                        # 1. 确保获取到二进制 PCM 数据
                        if audio_data:
                            if isinstance(audio_data, str):
                                pcm_data = base64.b64decode(audio_data)
                            else:
                                pcm_data = audio_data
                            
                            # 2. 编码为 speex/opus
                            # encode 返回的是帧列表 [bytes, bytes]
                            encoded_frames = self.encoder.encode(pcm_data)
                            
                            # Debug: 打印前几个字节的 Hex (仅打印每会话的前几帧)
                            if encoded_frames:
                                if not hasattr(self, '_debug_frame_count'):
                                    self._debug_frame_count = 0
                                
                                if self._debug_frame_count < 3:
                                    first_frame = encoded_frames[0]
                                    hex_preview = first_frame.hex()
                                    print(f"[私有化IAT] Encoded Frame {self._debug_frame_count}: {len(first_frame)} bytes, Hex: {hex_preview[:60]}...", flush=True)
                                    self._debug_frame_count += 1
                        else:
                            encoded_frames = []
                            pcm_data = b''

                        # 3. 如果是结束帧，处理剩余数据
                        if end_flag:
                            remaining_frames = self.encoder.finish()
                            if remaining_frames:
                                encoded_frames.extend(remaining_frames)
                            # 关闭编码器
                            self.encoder = None
                            print(f"[私有化IAT] 编码完成，剩余帧数: {len(remaining_frames)}", flush=True)
                        
                        # 4. 逐帧发送 (除了最后一帧如果 end_flag=True)
                        # 如果 end_flag 为 True，我们需要把最后一帧标记为 endFlag
                        
                        total_frames = len(encoded_frames)
                        
                        # 如果没有数据但 end_flag=True，发送空结束帧
                        if total_frames == 0 and end_flag:
                            self._send_payload("", end_flag=True)
                            return True
                        
                        # 发送所有帧
                        for idx, frame_data in enumerate(encoded_frames):
                            is_last_item = (idx == total_frames - 1)
                            # 只有当原始请求是 end_flag=True 且这是最后一帧时，才置为 endFlag=True
                            current_end_flag = (end_flag and is_last_item)
                            
                            encoded_b64 = base64.b64encode(frame_data).decode('utf-8')
                            self._send_payload(encoded_b64, end_flag=current_end_flag)
                            
                        return True
                        
                    except Exception as e:
                        print(f"[私有化IAT] 音频编码失败: {e}", flush=True)
                        return False

                # 未启用编码器 (RAW PCM)
                else:
                    # 如果传入的是 bytes，需要转为 Base64 发送给引擎
                    if isinstance(audio_data, bytes):
                        b64_data = base64.b64encode(audio_data).decode('utf-8')
                    else:
                        b64_data = audio_data
                    
                    self._send_payload(b64_data, end_flag=end_flag)
                    return True

        def _send_payload(self, b64_data, end_flag=False):
            payload = {"samples": b64_data}
            if end_flag:
                payload["endFlag"] = True
            
            try:
                payload_str = json.dumps(payload)
                
                if end_flag and b64_data:
                    # Case 1: Last data frame - send as TEXT (consistent with JSON protocol)
                    self.ws.send(payload_str, opcode=websocket.ABNF.OPCODE_TEXT)
                elif end_flag and not b64_data:
                    # Case 2: Empty end frame - send as TEXT
                    self.ws.send(payload_str, opcode=websocket.ABNF.OPCODE_TEXT)
                    print(f"[私有化IAT] 发送结束帧(空)", flush=True)
                else:
                    # Case 3: Normal data frame - send as TEXT
                    self.ws.send(payload_str, opcode=websocket.ABNF.OPCODE_TEXT)
            except Exception as e:
                print(f"[私有化IAT] 发送音频数据失败: {e}", flush=True)
                # Propagate error?
                raise e

        def _reconnect_ws(self):
            """尝试重新连接WebSocket"""
            with self._lock:
                try:
                    print(f"[私有化IAT] 正在尝试重连WebSocket...", flush=True)
                    if self.ws:
                        try:
                            self.ws.close()
                        except Exception:
                            pass
                    
                    # 移除超时设置
                    self.ws = websocket.create_connection(self.server_url)
                    self.ws_connected = True
                    self._ended = False # 重置结束标志
                    print(f"[私有化IAT] WebSocket重连成功", flush=True)
                    
                    # 重连后需要重新发送会话参数吗？
                    # 对于 IAT 协议，如果是断线重连，可能需要重新握手，或者引擎已经认为会话结束了。
                    # 这里假设引擎支持在同一会话内重连，或者我们只能尽力而为。
                    # 通常 IAT 是短连接模型，断开即结束。但在长连接模式下，如果只是网络闪断，也许能救回来。
                    # 安全起见，发送会话参数
                    try:
                        self.ws.send(json.dumps({"sessionParam": self._filtered_params()}))
                    except Exception:
                        pass
                        
                    # 重新启动接收线程
                    def receive_loop():
                        try:
                            while self.ws_connected:
                                try:
                                    message = self.ws.recv()
                                    if message:
                                        print(f"[私有化IAT] 收到引擎端消息(原始): {message}", flush=True)
                                        self._handle_engine_message(message)
                                except websocket.WebSocketConnectionClosedException:
                                    print(f"[私有化IAT] WebSocket连接已关闭", flush=True)
                                    break
                                except Exception as e:
                                    print(f"[私有化IAT] 接收消息异常: {e}", flush=True)
                                    break
                        except Exception as e:
                            print(f"[私有化IAT] 接收线程异常: {e}", flush=True)
                        finally:
                            self.ws_connected = False
                            try:
                                if self.ws:
                                    self.ws.close()
                            except:
                                pass
                    
                    threading.Thread(target=receive_loop, daemon=True).start()
                    return True
                except Exception as e:
                    print(f"[私有化IAT] 重连失败: {e}", flush=True)
                    self.ws_connected = False
                    return False

        def stop(self):
            try:
                self.send_samples("", True)
            except Exception:
                pass
            try:
                if self.ws:
                    self.ws.close()
            except Exception:
                pass
