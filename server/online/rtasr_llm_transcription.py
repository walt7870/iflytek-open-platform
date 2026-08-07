# -*- coding: utf-8 -*-

"""
实时转写（大模型版）模块
提供实时转写（大模型）功能的API类和路由

主要功能：
1. 连接讯飞实时转写（大模型）WebSocket服务
2. 处理前端发送的音频数据
3. 实时返回转写结果
4. 管理WebSocket连接生命周期

参考文档：https://www.xfyun.cn/doc/spark/asr_llm/rtasr_llm.html
"""

import base64
import datetime
import hashlib
import hmac
import json
import logging
import math
import os
import threading
import time
import re
import urllib.parse
import uuid
from urllib.parse import quote

import websocket
from dotenv import load_dotenv
from flask import Blueprint, jsonify, render_template, request
from flask_socketio import SocketIO, disconnect, emit
from websocket import WebSocketException, create_connection

try:
    from online.voiceprint_params import normalize_feature_ids
except ImportError:  # 包模式
    from .voiceprint_params import normalize_feature_ids

# 加载环境变量配置文件
load_dotenv()

# 创建Flask蓝图
rtasr_llm_bp = Blueprint('rtasr_llm', __name__)

# 配置日志
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# 全局配置：与服务端确认的固定参数 (参考 demo)
FIXED_PARAMS = {
    "audio_encode": "pcm_s16le",
    "lang": "autominor",
    "samplerate": "16000",  # 固定16k采样率
    "eos": "3000"
}
AUDIO_FRAME_SIZE = 1280  # 每帧音频字节数
FRAME_INTERVAL_MS = 40   # 每帧发送间隔


class RtasrLlmTranscriptionClient:
    """
    实时转写（大模型）客户端类
    """

    def __init__(self, app_id, access_key_id, access_key_secret, socketio_instance, session_id, params=None):
        self.app_id = app_id
        self.access_key_id = access_key_id
        self.access_key_secret = access_key_secret
        self.socketio = socketio_instance
        self.session_id = session_id
        self.params = params or {}

        self.base_ws_url = "wss://office-api-ast-dx.iflyaisol.com/ast/communicate/v1"
        self.ws = None
        # 外层会话生命周期：stop/close 时置 False。
        self._active = True
        # 内层讯飞会话生命周期：上游回 ls=True/end 后置 False，触发自动重连。
        self.is_connected = False
        self.recv_thread = None
        self.service_session_id = None # 服务端返回的sessionId
        self.audio_frame_count = 0
        self.audio_byte_count = 0
        self._send_lock = threading.Lock()
        self._has_real_audio = threading.Event()
        self._idle_keepalive_thread = None

        # 自动重连：上游因 eos 静音判断关闭后，缓存待发音频并重新建连。
        self._reconnect_lock = threading.Lock()
        self._reconnect_in_progress = False
        self._pending_audio = []  # 重连期间暂存的音频帧
        self._max_pending_frames = 250  # ~10s @ 40ms/frame，超出丢弃旧帧

        # 音频发送控制 (仅用于文件模式，实时流模式由前端控制节奏)
        self.is_sending_audio = False

    def _get_utc_time(self):
        """生成服务端要求的UTC时间格式：yyyy-MM-dd'T'HH:mm:ss+0800"""
        beijing_tz = datetime.timezone(datetime.timedelta(hours=8))
        now = datetime.datetime.now(beijing_tz)
        return now.strftime("%Y-%m-%dT%H:%M:%S%z")

    def _generate_auth_params(self):
        """生成鉴权参数"""
        auth_params = {
            "accessKeyId": self.access_key_id,
            "appId": self.app_id,
            "uuid": uuid.uuid4().hex,
            "utc": self._get_utc_time(),
            **FIXED_PARAMS
        }
        
        # 添加可选参数；前端传入时覆盖 demo 默认值。
        if self.params.get('lang'):
            auth_params['lang'] = self.params['lang']
        if self.params.get('recognized_language'):
            auth_params['recognized_language'] = self.params['recognized_language']
        if self.params.get('pd'):
            auth_params['pd'] = self.params['pd']
        if self.params.get('role_type'):
            auth_params['role_type'] = self.params['role_type']
        if self.params.get('feature_ids'):
            auth_params['feature_ids'] = self.params['feature_ids']
        if self.params.get('eng_spk_match') in ('0', '1', 0, 1):
            auth_params['eng_spk_match'] = str(self.params['eng_spk_match'])
        if self.params.get('eng_vad_mdn'):
            auth_params['eng_vad_mdn'] = self.params['eng_vad_mdn']
        if self.params.get('eng_punc'):
            auth_params['eng_punc'] = self.params['eng_punc']
        if self.params.get('eos'):
            auth_params['eos'] = self.params['eos']
        
        # 计算签名
        sorted_params = dict(sorted([
            (k, v) for k, v in auth_params.items()
            if v is not None and str(v).strip() != ""
        ]))
        
        base_str = "&".join([
            f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(v, safe='')}"
            for k, v in sorted_params.items()
        ])
        
        signature = hmac.new(
            self.access_key_secret.encode("utf-8"),
            base_str.encode("utf-8"),
            hashlib.sha1
        ).digest()
        
        auth_params["signature"] = base64.b64encode(signature).decode("utf-8")
        return auth_params

    def _friendly_connect_error(self, exc):
        raw = str(exc)
        match = re.search(r'Handshake status\s+(\d+)', raw)
        if not match:
            return f"连接失败: {raw}"

        code = match.group(1)
        hints = {
            "35031": (
                "实时转写大模型服务拒绝握手(35031)。请确认 APPID、APIKey/APISecret "
                "属于同一个已开通实时转写大模型的应用，并检查账号额度/有效期是否正常。"
            )
        }
        return hints.get(code, f"实时转写大模型服务拒绝握手({code}): {raw}")

    def connect(self, emit_connected=True):
        """建立WebSocket连接

        emit_connected=False 用于自动重连时，避免再向前端发 connected 事件。
        """
        try:
            auth_params = self._generate_auth_params()
            params_str = urllib.parse.urlencode(auth_params)
            full_ws_url = f"{self.base_ws_url}?{params_str}"

            logger.info(
                "连接大模型实时转写服务: %s appId=%s accessKeyId=%s",
                full_ws_url.split('?')[0],
                self.app_id,
                self.access_key_id[:6] + "***" if self.access_key_id else "",
            )

            self.ws = create_connection(
                full_ws_url,
                timeout=15,
                enable_multithread=True
            )
            # The 15s timeout is only meant to protect the handshake. Streaming ASR can
            # legitimately go quiet while waiting for VAD/final text, so recv must not
            # treat that silence as a fatal connection error.
            self.ws.settimeout(None)
            self.is_connected = True
            logger.info("大模型实时转写服务连接成功")

            if emit_connected:
                self._emit_connected()

            # 启动接收线程
            self.recv_thread = threading.Thread(target=self._recv_msg, daemon=True)
            self.recv_thread.start()
            self._start_idle_keepalive()

            return True
        except Exception as e:
            error_msg = self._friendly_connect_error(e)
            logger.error(error_msg)
            if emit_connected:
                self._emit_error(error_msg)
            return False

    def send_audio(self, audio_data):
        """发送音频数据 (二进制)"""
        return self._send_audio(audio_data, real_audio=True)

    def _send_audio(self, audio_data, real_audio=False):
        # 外层已停止：直接丢弃。
        if not self._active:
            return False

        # 上游会话已关闭但外层仍激活：暂存到缓冲，等重连后回放。
        if not self.ws or not self.is_connected:
            if real_audio:
                self._buffer_pending_audio(audio_data)
            return False
        try:
            with self._send_lock:
                if not self.ws or not self.is_connected:
                    if real_audio:
                        self._buffer_pending_audio(audio_data)
                    return False
                self.ws.send_binary(audio_data)
            if real_audio:
                self._has_real_audio.set()
            self.audio_frame_count += 1
            self.audio_byte_count += len(audio_data)
            if self.audio_frame_count == 1 or self.audio_frame_count % 50 == 0:
                peak, rms, nonzero_pct = self._audio_stats(audio_data)
                logger.debug(
                    "RTASR LLM 已转发音频 frame=%s bytes=%s total_bytes=%s peak=%s rms=%.1f nonzero=%.1f%%",
                    self.audio_frame_count,
                    len(audio_data),
                    self.audio_byte_count,
                    peak,
                    rms,
                    nonzero_pct,
                )
            return True
        except Exception as e:
            logger.error(f"发送音频失败: {str(e)}")
            # 不再向前端报错，让重连接管恢复。
            if real_audio:
                self._buffer_pending_audio(audio_data)
            self.is_connected = False
            return False

    def _buffer_pending_audio(self, audio_data):
        """缓存重连期间到达的真实音频帧；超出上限丢弃最旧的帧。"""
        if not self._active:
            return
        if len(self._pending_audio) >= self._max_pending_frames:
            self._pending_audio.pop(0)
        self._pending_audio.append(audio_data)

    def _audio_stats(self, audio_data):
        sample_count = len(audio_data) // 2
        if sample_count <= 0:
            return 0, 0.0, 0.0

        peak = 0
        sum_sq = 0
        nonzero = 0
        for i in range(0, sample_count * 2, 2):
            sample = int.from_bytes(audio_data[i:i + 2], byteorder='little', signed=True)
            abs_sample = abs(sample)
            if abs_sample:
                nonzero += 1
            if abs_sample > peak:
                peak = abs_sample
            sum_sq += sample * sample
        rms = math.sqrt(sum_sq / sample_count)
        return peak, rms, nonzero * 100 / sample_count

    def _start_idle_keepalive(self):
        """Send short silence while the browser is preparing the first real frame."""
        def keepalive():
            silence = b'\x00' * AUDIO_FRAME_SIZE
            deadline = time.time() + 8
            while self.is_connected and not self._has_real_audio.is_set() and time.time() < deadline:
                if not self._send_audio(silence, real_audio=False):
                    break
                time.sleep(FRAME_INTERVAL_MS / 1000)

        self._idle_keepalive_thread = threading.Thread(target=keepalive, daemon=True)
        self._idle_keepalive_thread.start()

    def send_end_signal(self):
        """发送结束信号"""
        # 用户主动停止：先关闭外层会话标记，避免上游 ls 触发自动重连
        self._active = False
        if not self.ws or not self.is_connected:
            return False
        try:
            end_msg = {"end": True}
            if self.service_session_id:
                end_msg["sessionId"] = self.service_session_id
            with self._send_lock:
                self.ws.send(json.dumps(end_msg))
            logger.info("发送结束信号成功")
            return True
        except Exception as e:
            logger.error(f"发送结束信号失败: {str(e)}")
            return False

    def _recv_msg(self):
        """接收消息循环"""
        logger.info("开始接收消息")
        upstream_session_closed_by_eos = False
        while self.is_connected and self.ws:
            try:
                msg = self.ws.recv()
                if not msg:
                    logger.info("服务端关闭连接")
                    break

                if isinstance(msg, str):
                    try:
                        msg_json = json.loads(msg)
                        logger.info(f"RTASR LLM 收到消息: {msg_json}")

                        # 更新会话ID
                        if (msg_json.get('msg_type') == 'action'
                            and 'sessionId' in msg_json.get('data', {})):
                            self.service_session_id = msg_json['data']['sessionId']

                        action_data = msg_json.get('data', {})
                        if (
                            msg_json.get('msg_type') == 'action'
                            and action_data.get('action') == 'end'
                            and action_data.get('code')
                            and action_data.get('code') != '0'
                        ):
                            error_msg = (
                                f"RTASR LLM 服务端结束: code={action_data.get('code')} "
                                f"message={action_data.get('message')}"
                            )
                            logger.error(error_msg)
                            self._emit_error(error_msg)

                        # 解析并发送结果
                        if msg_json.get('msg_type') == 'result':
                            self._process_and_emit_result(msg_json)
                            # ls=True 表示上游本次会话已结束（通常由 eos 静音端点触发）。
                            # 讯飞此时不会主动关闭 WebSocket，但后续音频不再处理 —— 必须主动断开重连。
                            result_data = msg_json.get('data', {})
                            if result_data.get('ls') is True and self._active:
                                upstream_session_closed_by_eos = True
                                logger.info("RTASR LLM 检测到 ls=True，主动关闭当前会话准备重连")
                                self.is_connected = False
                                try:
                                    if self.ws:
                                        self.ws.close()
                                except Exception:
                                    pass
                                break

                    except json.JSONDecodeError:
                        logger.warning(f"非JSON消息: {msg}")
                else:
                    logger.info(f"收到二进制消息，忽略")

            except websocket.WebSocketTimeoutException:
                logger.debug("RTASR LLM 接收等待超时，继续等待服务端结果")
                continue
            except WebSocketException as e:
                logger.error(f"WebSocket连接异常: {str(e)}")
                break
            except Exception as e:
                logger.error(f"接收异常: {str(e)}")
                break

        # 标记当前讯飞会话已结束（保持 self._active 状态由外层控制）
        self.is_connected = False

        # 触发自动重连：仅在上游主动 ls=True 关闭、且外层仍活跃时
        if upstream_session_closed_by_eos and self._active:
            logger.info("RTASR LLM 上游会话因 eos 结束，触发自动重连")
            threading.Thread(target=self._reconnect_upstream, daemon=True).start()
        else:
            self._emit_disconnected()

    def _reconnect_upstream(self):
        """重新建立讯飞上游会话；由 ls=True 触发，对前端透明。"""
        with self._reconnect_lock:
            if self._reconnect_in_progress or not self._active:
                return
            self._reconnect_in_progress = True
        try:
            # 关闭旧 ws
            if self.ws:
                try:
                    self.ws.close()
                except Exception:
                    pass
                self.ws = None
            # 重置内层会话状态，重连后由 connect() 重新置为 True
            self.service_session_id = None
            self._has_real_audio.clear()

            # 短暂退避，避免讯飞侧限流
            time.sleep(0.2)

            if not self._active:
                return

            self._notify_reconnecting()
            ok = self.connect(emit_connected=False)
            if not ok:
                logger.error("RTASR LLM 自动重连失败")
                self._emit_disconnected()
                return

            # 回放重连期间累积的音频帧
            buffered = self._pending_audio
            self._pending_audio = []
            replayed = 0
            for frame in buffered:
                if not self.is_connected or not self._active:
                    break
                if self._send_audio(frame, real_audio=True):
                    replayed += 1
            logger.info("RTASR LLM 重连成功，回放缓冲帧 %s/%s", replayed, len(buffered))
        finally:
            with self._reconnect_lock:
                self._reconnect_in_progress = False

    def _notify_reconnecting(self):
        """通知前端正在重连（不当作错误显示）"""
        if self.socketio:
            self.socketio.emit('rtasr_llm_status', {'status': 'reconnecting'}, room=self.session_id)

    def _process_and_emit_result(self, msg_json):
        """解析RTASR结果并发送给前端"""
        try:
            data = msg_json.get('data', {})
            cn = data.get('cn', {})
            st = cn.get('st', {})
            rt = st.get('rt', [])

            text = ''
            language = None
            role = None

            # 优先从 rt 层级提取角色（句子级别的角色标记）
            for item in rt:
                if not role and item.get('rl'):
                    role = item.get('rl')

            # 遍历提取文本、语言、角色（字级别）
            for item in rt:
                for ws in item.get('ws', []):
                    for cw in ws.get('cw', []):
                        text += cw.get('w', '')
                        # 提取语言信息
                        if not language and cw.get('lg'):
                            language = cw.get('lg')
                        # 字级别的角色标记（如果句子级别没有）
                        if not role and cw.get('rl'):
                            role = cw.get('rl')

            # 确保 role 始终有值（默认为 '0'）
            if role is None:
                role = '0'

            if text:
                # type="0"表示最终结果，type="1"表示中间结果
                is_final = st.get('type') == '0'

                result_data = {
                    'text': text,
                    'type': 'final' if is_final else 'interim',
                    'bg': st.get('bg'),
                    'ed': st.get('ed'),
                    'seg_id': data.get('seg_id'),
                    'language': language,
                    'role': role
                }
                logger.info(f"解析结果: {text} (final: {is_final}, bg: {st.get('bg')}, ed: {st.get('ed')}, lang: {language}, role: {role})")
                self._emit_result(result_data)

        except Exception as e:
            logger.error(f"解析转写结果失败: {e}")

    def _emit_connected(self):
        if self.socketio:
            self.socketio.emit('rtasr_llm_connected', room=self.session_id)

    def _emit_result(self, data):
        if self.socketio:
            self.socketio.emit('rtasr_llm_result', data, room=self.session_id)

    def _emit_error(self, error_msg):
        if self.socketio:
            self.socketio.emit('rtasr_llm_error', {'error': error_msg}, room=self.session_id)

    def _emit_disconnected(self):
        if self.socketio:
            self.socketio.emit('rtasr_llm_disconnected', room=self.session_id)

    def close(self):
        # 标记外层会话彻底结束，关闭重连机制
        self._active = False
        self.is_connected = False
        self._has_real_audio.set()
        self._pending_audio = []
        if self.ws:
            try:
                if self.ws.connected:
                    self.ws.close()
            except Exception:
                pass


# 全局变量：存储活跃的客户端实例
active_clients = {}

def init_socketio_events(socketio):
    @socketio.on('rtasr_llm_client_info')
    def handle_client_info(data):
        logger.info(
            "RTASR LLM 客户端信息 sid=%s remote=%s info=%s",
            request.sid,
            request.remote_addr,
            data or {},
        )

    @socketio.on('rtasr_llm_start')
    def handle_start(data):
        session_id = request.sid
        params = data.get('params', {})
        try:
            feature_ids = normalize_feature_ids(params.get('feature_ids'))
        except ValueError as exc:
            return {'success': False, 'message': str(exc)}
        if feature_ids:
            params['feature_ids'] = feature_ids
            params['role_type'] = '2'
            if str(params.get('eng_spk_match', '0')) not in ('0', '1'):
                return {'success': False, 'message': 'eng_spk_match 只能为 0 或 1'}
        else:
            params.pop('feature_ids', None)
            params.pop('eng_spk_match', None)
        logger.info(
            "RTASR LLM 启动请求 sid=%s transport=%s params=%s",
            session_id,
            request.environ.get('HTTP_SEC_WEBSOCKET_VERSION') and 'websocket' or 'polling/http',
            {
                key: ('***' if key.lower().endswith('secret') else value)
                for key, value in params.items()
            },
        )
        
        # 优先使用 .env 的专用大模型凭证，避免浏览器缓存的旧 AccessKey 覆盖服务端配置。
        app_id = os.getenv('RTASR_LLM_APP_ID') or params.get('appId')
        access_key_id = os.getenv('RTASR_LLM_ACCESS_KEY_ID') or params.get('accessKeyId')
        access_key_secret = os.getenv('RTASR_LLM_ACCESS_KEY_SECRET') or params.get('accessKeySecret')
        
        if not all([app_id, access_key_id, access_key_secret]):
            emit('rtasr_llm_error', {'code': 401, 'message': 'Missing credentials'})
            return {'success': False, 'message': 'Missing credentials'}

        client = RtasrLlmTranscriptionClient(app_id, access_key_id, access_key_secret, socketio, session_id, params)
        active_clients[session_id] = client
        if client.connect():
            emit('rtasr_llm_status', {'status': 'connected'})
            return {'success': True}
        else:
            active_clients.pop(session_id, None)
            emit('rtasr_llm_error', {'code': 500, 'message': 'Failed to connect to XFyun'})
            return {'success': False, 'message': 'Failed to connect to XFyun'}
        
    @socketio.on('rtasr_llm_audio')
    def handle_audio(data):
        session_id = request.sid
        client = active_clients.get(session_id)
        if not client:
            return
            
        audio_base64 = data.get('audio', '')
        if not audio_base64:
            return
            
        try:
            audio_bytes = base64.b64decode(audio_base64)
            if client.send_audio(audio_bytes):
                logger.debug("RTASR LLM 已发送音频帧: %s bytes", len(audio_bytes))
        except Exception as e:
            logger.error(f"处理音频失败: {e}")

    @socketio.on('rtasr_llm_stop')
    def handle_stop():
        session_id = request.sid
        client = active_clients.get(session_id)
        if client:
            client.send_end_signal()
            emit('rtasr_llm_stopped')
            def cleanup():
                current = active_clients.get(session_id)
                if current is client:
                    current.close()
                    active_clients.pop(session_id, None)
            threading.Timer(8, cleanup).start()

    @socketio.on('disconnect')
    def handle_disconnect():
        session_id = request.sid
        client = active_clients.get(session_id)
        if client:
            client.close()
            del active_clients[session_id]


# ==================== 路由定义 ====================

@rtasr_llm_bp.route('/api/rtasr_llm/credentials')
def get_credentials():
    return jsonify({
        'appId': os.getenv('RTASR_LLM_APP_ID', ''),
        'accessKeyId': os.getenv('RTASR_LLM_ACCESS_KEY_ID', ''),
        # Secret 不返回给前端
    })
