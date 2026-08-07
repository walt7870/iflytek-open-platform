# 顶部导入处
import array
import base64
import json
import logging
import os
import ssl
import threading
import time

import websocket
from flask import Blueprint, current_app, jsonify, render_template, request
from flask_socketio import emit

logger = logging.getLogger(__name__)

# 本地多方言蓝图
# Blueprint 和常量后，增加全局clients
local_dialect_bp = Blueprint('local_dialect', __name__)

# 存储客户端连接
clients = {}

# 全局变量存储临时配置
_temp_local_dialect_config = None

# 支持的方言/语言列表（可根据实际需求扩展/调整）
DIALECT_LANGUAGES = {
    "zh": "中文普通话",
    "cantonese": "粤语",
    "sichuan": "四川话",
    "shanghai": "上海话",
}

# 静态方言JSON加载（优先从静态文件，失败则回退内置字典）
def _load_dialects_from_json():
    try:
        project_root = os.path.dirname(os.path.abspath(__file__))
        parent_dir = os.path.dirname(project_root)
        json_path = os.path.join(parent_dir, 'kfptss', 'data', 'local_dialects.json')
        if os.path.exists(json_path):
            with open(json_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, dict) and data:
                    return data
    except Exception as e:
        logger.warning(f"加载静态方言JSON失败，使用内置字典: {e}")
    return DIALECT_LANGUAGES


def _truthy(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {'1', 'true', 'yes', 'y'}
    return False


def _extract_ws_text(result):
    """从私有化引擎 result.ws[].cw[].w 中提取文本。"""
    words = []
    for ws_item in result.get("ws", []) or []:
        for cw_item in ws_item.get("cw", []) or []:
            word = cw_item.get("w", "")
            if word:
                words.append(word)
    return ''.join(words)


class LocalDialectResultAccumulator:
    """按引擎返回字段维护句子级结果，避免中间结果和最终结果重复追加。"""

    def _init_result_state(self):
        self.result_text = ""
        self.result_segments = []
        self._segment_by_key = {}
        self._segment_order = []
        self._segment_finalized = set()
        self._active_segment_key = None
        self._auto_segment_index = 0

    def _is_final_result(self, result, header_status=None):
        msgtype = str(result.get("msgtype", "")).lower()
        if msgtype in {"sentence", "final", "sentence_end", "end"}:
            return True
        if _truthy(result.get("ls")) or _truthy(result.get("is_final")):
            return True
        return False

    def _next_auto_key(self):
        self._auto_segment_index += 1
        return f"auto:{self._auto_segment_index}"

    def _result_key(self, result, is_final):
        for field in ("sn", "sentence_id", "sid", "seg_id", "id", "seq", "rst_id"):
            value = result.get(field)
            if value is not None and value != "":
                return f"{field}:{value}"

        bg = result.get("bg")
        ed = result.get("ed")
        if bg is not None or ed is not None:
            return f"time:{bg or ''}:{ed or ''}"

        # 部分私有化引擎只用 msgtype 区分中间/最终，没有句子号。
        # 此时同一句的中间结果和最终结果共用 active key，最终结果覆盖中间结果。
        if self._active_segment_key and self._active_segment_key not in self._segment_finalized:
            key = self._active_segment_key
        else:
            key = self._next_auto_key()

        if not is_final:
            self._active_segment_key = key
        return key

    def _result_meta(self, result, response, key, is_final):
        header = response.get("header", {}) if isinstance(response, dict) else {}
        return {
            "segment_key": key,
            "msgtype": result.get("msgtype"),
            "sn": result.get("sn"),
            "ls": result.get("ls"),
            "bg": result.get("bg"),
            "ed": result.get("ed"),
            "pgs": result.get("pgs"),
            "rg": result.get("rg"),
            "header_status": header.get("status"),
            "trace_id": header.get("traceId") or header.get("trace_id"),
            "is_final": is_final,
        }

    def _apply_result_update(self, result_text, result, response):
        if not result_text or not result_text.strip():
            return None

        is_final = self._is_final_result(result, (response.get("header") or {}).get("status"))
        key = self._result_key(result, is_final)

        if key in self._segment_finalized and not is_final:
            logger.debug("忽略已完成句子的迟到中间结果: key=%s text=%s", key, result_text)
            return None

        existing = self._segment_by_key.get(key)
        if existing and existing.get("text") == result_text and existing.get("is_final") == is_final:
            logger.debug("忽略重复转写结果: key=%s text=%s", key, result_text)
            return None

        segment = {
            "key": key,
            "text": result_text,
            "is_final": is_final,
            "meta": self._result_meta(result, response, key, is_final),
        }

        if key not in self._segment_by_key:
            self._segment_order.append(key)
        self._segment_by_key[key] = segment

        if is_final:
            self._segment_finalized.add(key)
            if self._active_segment_key == key:
                self._active_segment_key = None

        self.result_segments = [
            self._segment_by_key[item_key]
            for item_key in self._segment_order
            if self._segment_by_key.get(item_key, {}).get("text")
        ]
        self.result_text = ''.join(segment["text"] for segment in self.result_segments)
        return segment

# 本地方言实时转写客户端
class LocalDialectRealtimeTranscriptionClient(LocalDialectResultAccumulator):
    """
    本地方言实时转写客户端，负责与内部WebSocket服务通信
    """
    def __init__(self, sid, language, socketio_instance):
        """
        初始化客户端
        :param sid: Socket.IO会话ID
        :param language: 语言代码
        :param socketio_instance: SocketIO实例，用于发送事件
        """
        self.sid = sid
        self.language = language
        self.socketio = socketio_instance
        self.ws = None
        self.is_connected = False
        self._init_result_state()
        
        # 获取服务地址
        self.ws_url = _get_service_url_from_config()
        
        # 音频缓冲区
        self.audio_buffer = b''
        self.frame_size = 1280  # 每一帧音频的大小
        self.frame_count = 0
        
        # 线程锁
        self._send_lock = threading.Lock()
        
        # 创建WebSocket连接
        self._connect()
    
    def _connect(self):
        """
        创建WebSocket连接
        """
        try:
            logger.info(f"正在连接WebSocket: {self.ws_url}")
            
            # 创建WebSocket连接
            self.ws = websocket.WebSocketApp(
                self.ws_url,
                on_open=self._on_open,
                on_message=self._on_message,
                on_error=self._on_error,
                on_close=self._on_close
            )
            
            # 在新线程中运行WebSocket连接
            def _run():
                # wss 时跳过证书校验
                sslopt = {"cert_reqs": ssl.CERT_NONE} if self.ws_url.startswith("wss") else None
                self.ws.run_forever(sslopt=sslopt)
            
            self.thread = threading.Thread(target=_run, daemon=True)
            self.thread.start()
            
        except Exception as e:
            logger.error(f"创建WebSocket连接失败: {str(e)}")
            self._emit_error(f"创建WebSocket连接失败: {str(e)}")
    
    def _on_open(self, ws):
        """
        WebSocket连接打开时的回调函数
        """
        try:
            logger.info("WebSocket连接已打开")
            
            # 标记为已连接
            self.is_connected = True
            
            # 通知前端连接成功
            self._emit_connected()
            
        except Exception as e:
            logger.error(f"连接建立后处理失败: {str(e)}")
            self._emit_error(f"连接建立后处理失败: {str(e)}")
    
    def _on_message(self, ws, message):
        """
        接收WebSocket消息的回调函数
        """
        try:
            # 解析JSON消息
            response = json.loads(message)
            logger.debug(f"收到消息: {response}")
            
            # 检查响应状态
            if response.get("header", {}).get("code", -1) != 0:
                error_msg = f"转写错误: {response}"
                logger.error(error_msg)
                self._emit_error(error_msg)
                return
                
            # 检查是否有结果
            payload = response.get("payload", {})
            result = payload.get("result", {})
            
            if result and "ws" in result and result["ws"]:
                result_text = _extract_ws_text(result)
                
                if result_text:
                    segment = self._apply_result_update(result_text, result, response)
                    if segment:
                        if segment["is_final"]:
                            logger.info(f"最终转写结果: {result_text}")
                        else:
                            logger.info(f"中间转写结果: {result_text}")

                        # 发送结果到前端
                        self._emit_result(segment)
            
            # 检查是否转写结束
            if response.get("header", {}).get("status") == 2:
                logger.info(f"本地方言实时转写完成，status=2，转写结果: {self.result_text}")
                # 发送文件转写完成消息，包含最终的转写结果
                self._emit_file_complete(self.result_text)
                # 发送连接断开消息
                self._emit_disconnected()
                ws.close()
                return

        except json.JSONDecodeError as e:
            logger.error(f"解析消息失败: {str(e)}")
        except Exception as e:
            logger.error(f"处理消息失败: {str(e)}")
    
    def _on_error(self, ws, error):
        """
        WebSocket错误的回调函数
        """
        logger.error(f"WebSocket错误: {str(error)}")
        self._emit_error(f"WebSocket错误: {str(error)}")
    
    def _on_close(self, ws, close_status_code, close_msg):
        """
        WebSocket连接关闭的回调函数
        """
        logger.info(f"WebSocket连接已关闭: {close_status_code} {close_msg}")
        self.is_connected = False
        self._emit_disconnected()
    
    def send_audio(self, audio_data):
        """
        发送音频数据
        :param audio_data: 音频数据（字节数组或Int16数组）
        """
        if not self.is_connected or not self.ws:
            logger.warning("WebSocket未连接，无法发送音频数据")
            return
        
        try:
            # 处理不同格式的音频数据
            if isinstance(audio_data, list):
                # Int16 数组格式
                pcm_array = array.array('h', audio_data)  # 'h' 为有符号16位
                pcm_bytes = pcm_array.tobytes()
            else:
                # 字节数组格式
                pcm_bytes = audio_data
            
            # 将音频数据添加到缓冲区
            self.audio_buffer += pcm_bytes
            
            # 按帧发送音频数据
            while len(self.audio_buffer) >= self.frame_size:
                # 取出一帧数据
                frame_data = self.audio_buffer[:self.frame_size]
                self.audio_buffer = self.audio_buffer[self.frame_size:]
                
                # 构建标准讯飞WebSocket协议请求对象
                request = {
                    "header": {
                        "traceId": f"dialect_{self.sid}",
                        "appId": "ast",  # 固定AppID
                        "bizId": "12345",
                        "status": 1 if self.frame_count > 0 else 0  # 0-第一帧，1-中间帧
                    },
                    "parameter": {
                        "engine": {
                            "wrec_param_language_name": self.language
                        }
                    },
                    "payload": {
                        "audio": {
                            "audio": base64.b64encode(frame_data).decode('utf-8')
                        }
                    }
                }
                
                # 发送数据
                with self._send_lock:
                    self.ws.send(json.dumps(request))
                self.frame_count += 1
                
        except Exception as e:
            logger.error(f"发送音频数据失败: {str(e)}")
            self._emit_error(f"发送音频数据失败: {str(e)}")
    
    def send_end_signal(self):
        """
        发送结束信号
        """
        if not self.is_connected or not self.ws:
            logger.warning("WebSocket未连接，无法发送结束信号")
            return
        
        try:
            # 发送剩余的音频数据（如果有）
            if self.audio_buffer:
                request = {
                    "header": {
                        "traceId": f"dialect_{self.sid}",
                        "appId": "ast",  # 固定AppID
                        "bizId": "12345",
                        "status": 2  # 2-最后一帧
                    },
                    "parameter": {
                        "engine": {
                            "wrec_param_language_name": self.language
                        }
                    },
                    "payload": {
                        "audio": {
                            "audio": base64.b64encode(self.audio_buffer).decode('utf-8')
                        }
                    }
                }
                with self._send_lock:
                    self.ws.send(json.dumps(request))
                self.audio_buffer = b''
            
            logger.info("已发送结束信号")
            
        except Exception as e:
            logger.error(f"发送结束信号失败: {str(e)}")
            self._emit_error(f"发送结束信号失败: {str(e)}")
    
    def close(self):
        """
        关闭WebSocket连接
        """
        try:
            if self.ws:
                self.ws.close()
                self.ws = None
            self.is_connected = False
            logger.info("WebSocket连接已关闭")
        except Exception as e:
            logger.error(f"关闭WebSocket连接失败: {str(e)}")
    
    def _emit_connected(self):
        """
        发送连接成功事件到前端
        """
        self.socketio.emit('local_dialect_connected', room=self.sid)
    
    def _emit_result(self, segment):
        """
        发送转写结果到前端（移除语种信息）
        :param segment: 已按返回字段去重后的句子结果
        """
        self.socketio.emit('local_dialect_result', {
            'text': segment['text'],
            'is_final': segment['is_final'],
            'segment_key': segment['key'],
            'meta': segment['meta'],
            'full_text': self.result_text,
        }, room=self.sid)
    
    def _emit_error(self, error_message):
        """
        发送错误消息到前端
        :param error_message: 错误消息
        """
        self.socketio.emit('local_dialect_error', {
            'error': error_message
        }, room=self.sid)
    
    def _emit_file_complete(self, transcription_text=""):
        """
        发送文件转写完成事件到前端
        """
        logger.info(f"发送文件转写完成事件，转写结果: {transcription_text}")
        self.socketio.emit('local_dialect_file_complete', {
            'success': True,
            'finished': True,
            'reason': 'normal',
            'transcription': transcription_text,
            'text': transcription_text,
            'result': transcription_text,
            'timestamp': time.time()
        }, room=self.sid)
    
    def _emit_disconnected(self):
        """
        发送连接断开事件到前端
        """
        self.socketio.emit('local_dialect_disconnected', room=self.sid)


# 更新服务URL，使用统一的配置系统
def _get_service_url_from_config():
    """获取本地方言转写服务的WebSocket URL
    优先使用临时配置，如果没有则使用默认配置
    """
    if _temp_local_dialect_config:
        return _temp_local_dialect_config.url
    else:
        from config import get_service_url
        return get_service_url('dialect')


# Socket.IO 事件注册函数
def init_socketio_events(socketio):
    """
    初始化Socket.IO事件
    :param socketio: Socket.IO实例
    """
    @socketio.on('start_local_dialect_transcription')
    def handle_start_local_dialect_transcription(data):
        """
        处理开始转写事件
        :param data: 事件数据，包含language字段
        """
        sid = request.sid
        language = data.get('language', 'zh')
        
        try:
            # 创建新客户端
            client = LocalDialectRealtimeTranscriptionClient(sid, language, socketio)
            clients[sid] = client
            
            logger.info(f"客户端 {sid} 开始本地方言实时转写，语言: {language}")
            
        except Exception as e:
            logger.error(f"启动转写失败: {str(e)}")
            socketio.emit('local_dialect_error', {'error': f"启动转写失败: {str(e)}"}, room=sid)

    @socketio.on('local_dialect_audio_data')
    def handle_local_dialect_audio_data(data):
        """
        处理音频数据事件
        :param data: 事件数据，包含audio_data字段或audio字段
        """
        sid = request.sid
        
        if sid not in clients:
            logger.warning(f"客户端 {sid} 未初始化转写服务")
            return
        
        try:
            # 获取音频数据，兼容不同的字段名
            audio_data = data.get('audio_data') or data.get('audio')
            if not audio_data:
                return
            
            # 处理不同格式的音频数据
            if isinstance(audio_data, str):
                # base64编码的音频数据
                audio_bytes = base64.b64decode(audio_data)
                clients[sid].send_audio(audio_bytes)
            elif isinstance(audio_data, list):
                # Int16数组格式
                clients[sid].send_audio(audio_data)
            
        except Exception as e:
            logger.error(f"处理音频数据失败: {str(e)}")
            socketio.emit('local_dialect_error', {'error': str(e)}, room=sid)

    @socketio.on('stop_local_dialect_transcription')
    def handle_stop_local_dialect_transcription():
        """
        处理停止转写事件
        """
        sid = request.sid
        
        if sid not in clients:
            logger.warning(f"客户端 {sid} 未初始化转写服务")
            return
        
        try:
            # 发送结束信号
            clients[sid].send_end_signal()
            
            # 关闭连接
            clients[sid].close()
            
            # 移除客户端
            del clients[sid]
            
            # 通知前端
            socketio.emit('local_dialect_stopped', room=sid)
            
            logger.info(f"客户端 {sid} 停止转写")
            
        except Exception as e:
            logger.error(f"停止转写失败: {str(e)}")
            socketio.emit('local_dialect_error', {'error': str(e)}, room=sid)

    @socketio.on('disconnect')
    def handle_disconnect():
        """
        处理客户端断开连接事件
        """
        sid = request.sid
        
        if sid in clients:
            try:
                # 关闭连接
                clients[sid].close()
                
                # 移除客户端
                del clients[sid]
                
                logger.info(f"客户端 {sid} 断开连接")
                
            except Exception as e:
                logger.error(f"处理断开连接失败: {str(e)}")


# 页面与API路由
@local_dialect_bp.route('/local-dialect')
def local_dialect_page():
    return render_template('private/local_dialect.html')


@local_dialect_bp.route('/api/local-dialect/languages')
def local_dialect_languages():
    # 优先使用静态JSON，失败回退到内置字典
    data = _load_dialects_from_json()
    return jsonify(data)


class WebSocketDialectTranscriptionWithSocketIO(LocalDialectResultAccumulator):
    """带Socket.IO实时推送的方言转写类（私有化服务版本）"""
    
    def __init__(self, audio_file_path, socketio, sid, language='zh', hotwords=None):
        """初始化转写类
        
        Args:
            audio_file_path: 音频文件路径
            socketio: Socket.IO实例
            sid: 客户端会话ID
            language: 转写语言，默认为中文
            hotwords: 热词列表，可选参数
        """
        # 使用统一配置，不需要API凭证
        self.appid = "ast"  # 固定AppID
        self.audio_file_path = audio_file_path
        self.language = language
        self.socketio = socketio
        self.sid = sid
        self.hotwords = hotwords
        self._init_result_state()
        # 使用统一配置获取服务地址
        self.ws_url = _get_service_url_from_config()
        self.ws = None
        self.is_finished = False
        self.error_msg = None
        self.is_connected = False  # 添加连接状态标志
        
        # 耗时统计相关变量
        self.start_time = None  # 开始推送文件的时间
        self.push_end_time = None  # 文件推送结束的时间
        self.first_result_time = None  # 首次返回结果的时间
        self.has_received_first_result = False  # 是否已收到首次结果
    
    def _on_message(self, ws, message):
        """处理接收到的WebSocket消息"""
        logger.info("🔥 _on_message 方法被调用了！")
        try:
            message = json.loads(message)
            logger.info(f"🔥 收到WebSocket消息: {json.dumps(message, ensure_ascii=False)}")
            
            # 记录首次结果时间
            if not self.has_received_first_result:
                self.first_result_time = time.time()
                self.has_received_first_result = True
                logger.info(f"首次结果返回: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.first_result_time))}")
            
            # 安全地获取header信息
            header = message.get("header", {})
            code = header.get("code", -1)
            status = header.get("status", 0)
            
            if code != 0:
                # 某些引擎在会话结束后会发送 1010 timeout 告知关闭，视为正常收尾
                if code == 1010:
                    logger.info("收到服务端超时(1010)通知，作为正常收尾处理")
                    self.is_connected = False
                    # 若尚未标记完成，则以已有结果作为完成并推送
                    if not self.is_finished:
                        self.is_finished = True
                        self.socketio.emit('local_dialect_file_complete', {
                            'success': True,
                            'finished': True,
                            'reason': 'timeout',
                            'text': self.result_text,
                            'transcription': self.result_text,
                            'segments': self.result_segments
                        }, room=self.sid)
                    try:
                        ws.close()
                    except Exception:
                        pass
                    return
                # 其他非零错误码，按错误处理
                logger.error(f"请求错误：{code}")
                self.is_connected = False  # 更新连接状态
                self.error_msg = f"请求错误，错误码：{code}"
                # 发送错误到前端
                self.socketio.emit('local_dialect_file_error', {
                    'error': self.error_msg
                }, room=self.sid)
                ws.close()
                return
            
            payload = message.get("payload")
            if payload:
                # 安全地获取result数据
                result_data = payload.get("result", {})
                
                # 处理两种消息格式：
                # 1. 直接包含result对象的格式（当前引擎返回的格式）
                # 2. base64编码的text字段格式
                text = None
                text_base64 = result_data.get("text", "")
                
                if text_base64:
                    # 处理base64编码的text字段
                    try:
                        text = json.loads(str(base64.b64decode(text_base64), "utf8"))
                        logger.info(f"解析base64编码的结果: {json.dumps(text, ensure_ascii=False)}")
                    except Exception as e:
                        logger.error(f"解析base64编码失败: {e}")
                        text = None
                else:
                    # 直接使用result对象（当前引擎返回的格式）
                    text = result_data
                    logger.info(f"直接使用result对象: {json.dumps(text, ensure_ascii=False)}")
                
                if text and 'ws' in text:
                    result = _extract_ws_text(text)
                    
                    if result.strip():  # 只有当结果不为空时才处理
                        segment = self._apply_result_update(result, text, message)
                        if not segment:
                            logger.debug("跳过重复文件转写结果: %s", result)
                            segment = None
                        else:
                            logger.info(f"实时转写结果: {result}")
                    
                        # 检测方言类型
                        detected_dialect = 'mulacc'  # 默认值
                        
                        # 尝试从不同位置获取方言信息
                        try:
                            # 优先从主消息中获取方言信息
                            if 'dialect' in message:
                                detected_dialect = message['dialect']
                            elif 'accent' in message:
                                detected_dialect = message['accent']
                            # 从text中获取方言信息
                            elif 'dialect' in text:
                                detected_dialect = text['dialect']
                            elif 'accent' in text:
                                detected_dialect = text['accent']
                            # 从payload中获取方言信息
                            elif payload and 'dialect' in payload:
                                detected_dialect = payload['dialect']
                            elif payload and 'accent' in payload:
                                detected_dialect = payload['accent']
                        except Exception as e:
                            logger.warning(f"检测方言类型时出错: {e}")
                        
                        # 实时推送结果到前端
                        if segment:
                            logger.info("发送本地方言文件转写结果: key=%s final=%s msgtype=%s text=%s",
                                        segment['key'], segment['is_final'], text.get('msgtype'), result)

                            self.socketio.emit('local_dialect_file_result', {
                                'text': segment['text'],
                                'is_final': segment['is_final'],
                                'segment_key': segment['key'],
                                'meta': segment['meta'],
                                'dialect': detected_dialect,
                                'full_text': self.result_text
                            }, room=self.sid)

                            logger.info("本地方言文件转写结果已发送")
            
            if status == 2:
                self.is_finished = True
                self.is_connected = False  # 更新连接状态
                # 发送完成信号到前端
                self.socketio.emit('local_dialect_file_complete', {
                    'success': True,
                    'finished': True,
                    'reason': 'eof',
                    'text': self.result_text,
                    'transcription': self.result_text,
                    'segments': self.result_segments
                }, room=self.sid)
                ws.close()
                
        except Exception as e:
            logger.error(f"🔥 处理消息时出错: {e}")
            logger.error(f"🔥 原始消息内容: {message}")
            import traceback
            logger.error(f"🔥 错误堆栈: {traceback.format_exc()}")
            self.is_connected = False  # 更新连接状态
            self.error_msg = f"处理消息时出错: {str(e)}"
            self.socketio.emit('local_dialect_file_error', {
                'error': self.error_msg
            }, room=self.sid)
    
    def _on_error(self, ws, error):
        """处理WebSocket错误"""
        logger.error(f"WebSocket错误: {error}")
        self.is_connected = False  # 更新连接状态
        self.error_msg = f"连接错误: {error}"
        self.socketio.emit('local_dialect_file_error', {
            'error': self.error_msg
        }, room=self.sid)
    
    def _on_close(self, ws, close_status_code, close_msg):
        """处理WebSocket关闭"""
        logger.info("WebSocket连接已关闭")
        self.is_connected = False  # 更新连接状态
        self.socketio.emit('local_dialect_file_disconnected', room=self.sid)
    
    def _on_open(self, ws):
        """处理WebSocket连接建立"""
        import _thread as thread
        
        logger.info("🔥 WebSocket连接已建立，_on_open被调用！")
        
        # 更新连接状态
        self.is_connected = True
        
        # 发送连接成功信号到前端
        self.socketio.emit('local_dialect_file_connected', room=self.sid)
        logger.info(f"🔥 已发送连接成功信号到前端，sid: {self.sid}")
        
        # 记录开始推送文件的时间
        self.start_time = time.time()
        logger.info(f"🔥 开始推送文件: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.start_time))}")
        
        # 映射语言参数
        mapped_language = self._map_language(self.language)
        logger.info(f"🔥 原始语言参数: {self.language}")
        logger.info(f"🔥 映射后的语言参数: {mapped_language}")
        
        def run(*args):
            frameSize = 1280  # 每一帧的音频大小
            intervel = 0.04  # 发送音频间隔(单位:s)
            status = 0  # 音频的状态信息，标识音频是第一帧，还是中间帧、最后一帧

            with open(self.audio_file_path, "rb") as fp:
                while True:
                    # 检查连接状态
                    if not self.is_connected:
                        logger.info("WebSocket连接已断开，停止发送音频数据")
                        break
                        
                    buf = fp.read(frameSize)
                    if not buf:
                        # 文件读取完毕，记录推送结束时间
                        self.push_end_time = time.time()
                        logger.info(f"文件推送完成: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.push_end_time))}")
                        break
                    
                    # 音频编码
                    audio = str(base64.b64encode(buf), 'utf-8')

                    # 第一帧处理
                    if status == 0:
                        # 构建请求对象，参考多语言转写的格式
                        d = {
                            "header": {
                                "traceId": "demo8888888",
                                "appId": self.appid,
                                "bizId": "12345",
                                "status": 0  # 0-第一帧音频
                            },
                            "parameter": {
                                "engine": {
                                    # 根据语言设置参数
                                    "wrec_param_language_name": mapped_language
                                }
                            },
                            "payload": {
                                "audio": {
                                    "audio": audio
                                }
                            }
                        }
                        logger.info(f"WebSocket请求参数: {json.dumps(d, ensure_ascii=False)}")
                        try:
                            ws.send(json.dumps(d))
                            status = 1  # 中间帧
                        except Exception as e:
                            logger.error(f"发送第一帧数据失败: {e}")
                            break
                    # 中间帧处理
                    elif status == 1:
                        d = {
                            "header": {
                                "traceId": "demo8888888",
                                "appId": self.appid,
                                "bizId": "12345",
                                "status": 1  # 1-中间帧音频
                            },
                            "payload": {
                                "audio": {
                                    "audio": audio
                                }
                            }
                        }
                        try:
                            ws.send(json.dumps(d))
                        except Exception as e:
                            logger.error(f"发送中间帧数据失败: {e}")
                            break
                    # 文件读取完毕时已经在上面break了，不需要处理最后一帧

                    # 模拟音频采样间隔
                    time.sleep(intervel)

        thread.start_new_thread(run, ())
    
    def _create_url(self):
        """创建WebSocket连接URL"""
        # 直接返回WebSocket URL，不需要额外的鉴权参数
        return self.ws_url
    
    def _map_language(self, language):
        """将我们的语言代码映射到服务端使用的语言代码"""
        # 直接使用前端传入的语言代码，只对特殊情况进行映射
        language_map = {
            'cn': 'zh',  # 中文特殊映射
        }
        return language_map.get(language, language)
    
    def transcribe(self):
        """执行方言转写"""
        try:
            # 直接使用配置的WebSocket URL，不需要鉴权
            logger.info(f"🔥 WebSocket URL: {self.ws_url}")
            
            # 创建WebSocket连接
            websocket.enableTrace(False)
            logger.info("🔥 正在创建WebSocket连接...")
            self.ws = websocket.WebSocketApp(
                self.ws_url,
                on_message=self._on_message,
                on_error=self._on_error,
                on_close=self._on_close
            )
            self.ws.on_open = self._on_open
            logger.info("🔥 WebSocket连接对象创建完成，回调函数已绑定")
            
            # 运行WebSocket连接
            self.ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE})
            
            # 检查转写结果
            if self.error_msg:
                return {"error": self.error_msg}
            
            if not self.is_finished:
                return {"error": "转写未正常完成"}
            
            return {
                "success": True,
                "text": self.result_text,
                "segments": self.result_segments
            }
            
        except Exception as e:
            logger.error(f"转写过程中出错: {e}")
            error_msg = f"转写过程中出错: {str(e)}"
            self.socketio.emit('local_dialect_file_error', {
                'error': error_msg
            }, room=self.sid)
            return {"error": error_msg}


@local_dialect_bp.route('/api/local-dialect/transcribe', methods=['POST'])
def local_dialect_transcribe_file():
    import os
    import tempfile
    try:
        # 导入必要的模块
        try:
            from .audio_converter import AudioConverter
            from .dialect_transcription import (WebSocketDialectTranscription,
                                                get_credentials)
        except ImportError:
            from audio_converter import AudioConverter
            from dialect_transcription import (WebSocketDialectTranscription,
                                               get_credentials)
        
        if 'audio' not in request.files:
            return jsonify({"success": False, "error": "缺少音频文件"}), 400
        
        file = request.files['audio']
        if file.filename == '':
            return jsonify({"success": False, "error": "没有选择音频文件"}), 400
            
        language = request.form.get('language', 'zh')
        use_socketio = request.form.get('use_socketio', 'false').lower() == 'true'
        sid = request.form.get('sid', '')  # 获取客户端会话ID
        
        logger.info(f"收到文件转写请求，文件名: {file.filename}, 语言: {language}, Socket.IO: {use_socketio}")
        
        # 保存上传的文件
        temp_dir = tempfile.mkdtemp()
        original_file_path = os.path.join(temp_dir, file.filename)
        file.save(original_file_path)
        
        # 音频格式转换
        converted_file_path = original_file_path
        conversion_error = None
        
        # 检查是否需要转换音频格式
        if not AudioConverter.is_wav_or_pcm(original_file_path):
            logger.info(f"检测到非WAV/PCM格式，开始转换: {file.filename}")
            converted_file_path, conversion_error = AudioConverter.convert_to_wav(original_file_path)
            
            if conversion_error:
                logger.error(f"音频转换失败: {conversion_error}")
                # 清理临时文件
                try:
                    os.remove(original_file_path)
                    os.rmdir(temp_dir)
                except:
                    pass
                return jsonify({"success": False, "error": f"音频格式转换失败: {conversion_error}"}), 400
            else:
                logger.info(f"音频转换成功: {converted_file_path}")
        else:
            logger.info(f"音频格式无需转换: {file.filename}")
        
        # 本地方言转写连接私有化服务器，不需要检查API凭证
        
        # 根据是否使用Socket.IO选择不同的转写方式
        if use_socketio and sid:
            # 使用带Socket.IO实时推送的转写方式
            from flask import current_app
            socketio = current_app.extensions.get('socketio')
            
            if socketio:
                # 在主线程中获取语言参数
                language = request.form.get('language', 'zh')
                
                def run_transcription():
                    transcriber = WebSocketDialectTranscriptionWithSocketIO(
                        audio_file_path=converted_file_path,
                        socketio=socketio,
                        sid=sid,
                        language=language,
                        hotwords=None
                    )
                    result = transcriber.transcribe()
                    
                    # 清理临时文件
                    try:
                        if os.path.exists(original_file_path):
                            os.remove(original_file_path)
                        if converted_file_path != original_file_path and os.path.exists(converted_file_path):
                            os.remove(converted_file_path)
                        os.rmdir(temp_dir)
                    except Exception as e:
                        logger.warning(f"清理临时文件失败: {e}")
                
                # 在后台线程中运行转写
                import threading
                thread = threading.Thread(target=run_transcription)
                thread.daemon = True
                thread.start()
                
                return jsonify({
                    "success": True,
                    "message": "文件转写已开始，结果将通过Socket.IO实时推送",
                    "use_socketio": True
                })
            else:
                logger.warning("Socket.IO未初始化，回退到普通模式")
                use_socketio = False
        
        # 使用普通WebSocket方式进行方言转写（不带Socket.IO推送）
        transcriber = WebSocketDialectTranscription(
            appid="",  # 本地方言转写不需要API凭证
            api_key="",
            api_secret="",
            audio_file_path=converted_file_path,
            hotwords=None
        )
        result = transcriber.transcribe()
        
        # 清理临时文件
        try:
            # 删除原始文件
            if os.path.exists(original_file_path):
                os.remove(original_file_path)
            
            # 如果转换了文件，也要删除转换后的文件
            if converted_file_path != original_file_path and os.path.exists(converted_file_path):
                os.remove(converted_file_path)
            
            # 删除临时目录
            os.rmdir(temp_dir)
        except Exception as e:
            logger.warning(f"清理临时文件失败: {e}")
            pass
        
        if 'error' in result:
            logger.error(f"转写失败: {result['error']}")
            return jsonify({"success": False, "error": result['error']}), 500
        
        # 构建返回结果
        transcription_result = {
            "text": result.get('text', ''),
            "segments": result.get('segments', [])
        }
        
        logger.info(f"文件转写完成，返回结果: {transcription_result['text'][:50]}...")
        
        return jsonify({
            "success": True, 
            "transcription": transcription_result['text'],
            "result": transcription_result,
            "use_socketio": use_socketio
        })
        
    except Exception as e:
        logger.exception("File transcription failed")
        return jsonify({"success": False, "error": str(e)}), 500


@local_dialect_bp.route('/api/local-dialect/config')
def get_service_config():
    """
    获取本地方言转写服务配置信息
    """
    from config import transcription_config

    # 如果有临时配置，使用临时配置；否则使用默认配置
    if _temp_local_dialect_config:
        config = _temp_local_dialect_config
    else:
        config = transcription_config.DIALECT
    
    return jsonify({
        'service_type': '私有化服务',
        'host': config.host,
        'port': config.port,
        'path': config.path,
        'protocol': config.protocol,
        'url': config.url,
        'base_url': config.base_url
    })


@local_dialect_bp.route('/api/local-dialect/config', methods=['POST'])
def update_service_config():
    """
    更新本地方言转写服务配置
    """
    global _temp_local_dialect_config
    
    try:
        data = request.get_json()
        
        # 验证必需字段
        required_fields = ['host', 'port', 'path', 'protocol']
        for field in required_fields:
            if field not in data:
                return jsonify({'error': f'缺少必需字段: {field}'}), 400
        
        # 验证协议
        if data['protocol'] not in ['ws', 'wss']:
            return jsonify({'error': '协议必须是 ws 或 wss'}), 400
        
        # 验证端口
        try:
            port = int(data['port'])
            if port < 1 or port > 65535:
                raise ValueError()
        except ValueError:
            return jsonify({'error': '端口必须是1-65535之间的整数'}), 400
        
        # 创建临时配置对象（不修改原始配置）
        class TempConfig:
            def __init__(self, host, port, path, protocol):
                self.host = host
                self.port = port
                self.path = path
                self.protocol = protocol
            
            @property
            def url(self):
                return f"{self.protocol}://{self.host}:{self.port}{self.path}"
            
            @property
            def base_url(self):
                return f"{self.protocol}://{self.host}:{self.port}"
        
        # 创建临时配置实例
        _temp_local_dialect_config = TempConfig(
            host=data['host'],
            port=port,
            path=data['path'],
            protocol=data['protocol']
        )
        
        return jsonify({
            'success': True,
            'message': '配置更新成功（临时生效，重启后恢复）',
            'config': {
                'service_type': '私有化服务',
                'host': _temp_local_dialect_config.host,
                'port': _temp_local_dialect_config.port,
                'path': _temp_local_dialect_config.path,
                'protocol': _temp_local_dialect_config.protocol,
                'url': _temp_local_dialect_config.url,
                'base_url': _temp_local_dialect_config.base_url
            }
        })
        
    except Exception as e:
        logger.error(f"更新配置失败: {str(e)}")
        return jsonify({'error': f'更新配置失败: {str(e)}'}), 500
