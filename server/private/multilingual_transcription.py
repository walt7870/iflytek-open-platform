import base64
import json
import logging
import os
import sys
import tempfile
import threading
import time
import uuid

import websocket
from config import get_api_credentials, get_service_url
from dotenv import load_dotenv
from flask import Blueprint, jsonify, render_template, request
from flask_socketio import emit

# 加载环境变量
load_dotenv()

# 导入音频转换工具
from audio_converter import AudioConverter

# 配置日志
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# 创建蓝图
multilingual_bp = Blueprint('multilingual', __name__)

# 存储客户端连接
clients = {}

# 支持的语言列表
TRANSCRIPTION_LANGUAGES = {
    "zh": "中文",
    "en": "英文",
    "ja": "日语",
    "ko": "韩语",
    "ru": "俄语",
    "fr": "法语",
    "es": "西班牙语",
    "ar": "阿拉伯语",
    "de": "德语",
    "th": "泰语",
    "vi": "越南语",
    "my": "缅甸语",
    "hi": "印地语",
    "pt": "葡萄牙语",
    "it": "意大利语",
    "ms": "马来语",
    "id": "印尼语",
    "fil": "菲律宾语",
    "tr": "土耳其语",
    "el": "希腊语",
    "cs": "捷克语",
    "ur": "乌尔都语",
    "bn": "孟加拉语",
    "ta": "泰米尔语",
    "uk": "乌克兰语",
    "kk": "哈萨克语",
    "uz": "乌兹别克语",
    "pl": "波兰语",
    "mn": "蒙古语",
    "sw": "斯瓦西里语",
    "ha": "豪撒语",
    "fa": "波斯语",
    "nl": "荷兰语",
    "sv": "瑞典语",
    "ro": "罗马尼亚语",
    "bg": "保加利亚语",
    "ug": "维吾尔语",
    "tib": "藏语"
}


class MultilingualRealtimeTranscriptionClient:
    """
    多语种实时转写客户端，负责与内部WebSocket服务通信
    """
    def __init__(self, sid, language, socketio_instance):
        """
        初始化客户端
        :param sid: Socket.IO会话ID
        :param language: 语言代码，多语言以'|'分隔
        :param socketio_instance: SocketIO实例，用于发送事件
        """
        self.sid = sid
        self.language = language
        self.socketio = socketio_instance
        self.ws = None
        self.is_connected = False
        self.detected_languages = set()
        
        # 使用统一配置获取服务地址
        self.appid = "ast"  # 固定AppID
        self.ws_url = get_multilingual_service_url()  # 使用新的URL获取函数
        
        # 音频缓冲区
        self.audio_buffer = b''
        self.frame_size = 1280  # 每一帧音频的大小
        self.frame_count = 0
        
        # 耗时统计相关变量
        self.connection_start_time = None  # 开始建立连接的时间
        self.connection_established_time = None  # 连接建立完成的时间
        self.first_result_time = None  # 首次返回结果的时间
        self.has_received_first_result = False  # 是否已收到首次结果
        
        # 创建WebSocket连接
        self._connect()
    
    def _map_language(self, language):
        """将语言代码映射到内部服务使用的格式
        
        支持单个语言代码或以'|'分隔的多个语言代码
        """
        # 直接使用前端传入的语言代码，只对特殊情况进行映射
        language_map = {
            'cn': 'zh',  # 中文特殊映射
        }
        
        # 处理多语种情况（以'|'分隔的语言代码）
        if '|' in language:
            # 分割多个语言代码并映射每一个
            language_codes = language.split('|')
            # 确保每个语言代码都被正确映射
            mapped_codes = []
            for code in language_codes:
                code = code.strip()  # 移除可能的空格
                mapped_code = language_map.get(code, code)
                if mapped_code:  # 确保不添加空的语言代码
                    mapped_codes.append(mapped_code)
            # 重新以'|'连接，确保至少有一个有效的语言代码
            if mapped_codes:
                return '|'.join(mapped_codes)
            else:
                return 'zh'  # 默认返回中文
        else:
            # 单个语言代码的情况
            return language_map.get(language, language)  # 默认直接使用传入的语言代码
    
    def _connect(self):
        """
        创建WebSocket连接
        """
        try:
            # 记录开始建立连接的时间
            self.connection_start_time = time.time()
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
            threading.Thread(target=self.ws.run_forever).start()
            
        except Exception as e:
            logger.error(f"创建WebSocket连接失败: {str(e)}")
            self._emit_error(f"创建WebSocket连接失败: {str(e)}")
    
    def _on_open(self, ws):
        """
        WebSocket连接打开时的回调函数
        :param ws: WebSocket连接
        """
        try:
            # 记录连接建立完成的时间
            self.connection_established_time = time.time()
            
            # 计算连接建立耗时
            if self.connection_start_time:
                connection_duration = self.connection_established_time - self.connection_start_time
                logger.info(f"WebSocket连接已打开，连接建立耗时: {connection_duration:.3f}秒")
            else:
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
        :param ws: WebSocket连接
        :param message: 接收到的消息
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
            
            # 检查是否转写结束
            if response.get("header", {}).get("status") == 2:
                # 如果有Socket.IO支持，发送转写完成消息
                self._emit_disconnected()
                ws.close()
                return
            
            # 提取转写结果
            if result and "ws" in result and result["ws"]:
                # 记录首次返回结果的时间（只记录一次）
                if not self.has_received_first_result:
                    self.first_result_time = time.time()
                    self.has_received_first_result = True
                    
                    # 计算从连接建立到首次结果的耗时
                    if self.connection_established_time:
                        first_result_duration = self.first_result_time - self.connection_established_time
                        logger.info(f"首次返回结果，从连接建立到首次结果耗时: {first_result_duration:.3f}秒")
                        
                        # 计算从开始连接到首次结果的总耗时
                        if self.connection_start_time:
                            total_duration = self.first_result_time - self.connection_start_time
                            logger.info(f"从开始连接到首次结果总耗时: {total_duration:.3f}秒")
                
                # 识别的语种
                current_language = None
                if len(result["ws"]) > 0 and len(result["ws"][0]["cw"]) > 0:
                    lg = result["ws"][0]["cw"][0].get("lg", "")
                    if lg:
                        current_language = lg
                        if lg not in self.detected_languages:
                            # 记录识别到的语种
                            self.detected_languages.add(lg)
                            language_name = TRANSCRIPTION_LANGUAGES.get(lg, lg)
                            logger.info(f"检测到语言: {lg} ({language_name})")
                            # 发送语言检测结果到前端
                            self._emit_result("", False, lg)
                
                # 处理转写结果 - 支持中间结果和最终结果
                result_text = ""
                for ws_item in result["ws"]:
                    if "cw" in ws_item and ws_item["cw"]:
                        result_text += ws_item["cw"][0].get("w", "")
                
                if result_text:
                    # 判断是否为最终结果
                    is_final = result.get("msgtype") == "sentence"
                    
                    if is_final:
                        logger.info(f"最终转写结果: {result_text} (语言: {current_language})")
                    else:
                        logger.info(f"中间转写结果: {result_text} (语言: {current_language})")
                    
                    # 发送结果到前端，使用当前句子的语言而不是第一个检测到的语言
                    self._emit_result(result_text, is_final, current_language)
                        
        except json.JSONDecodeError as e:
            logger.error(f"解析消息失败: {str(e)}")
        except Exception as e:
            logger.error(f"处理消息失败: {str(e)}")
    
    def _on_error(self, ws, error):
        """
        WebSocket错误的回调函数
        :param ws: WebSocket连接
        :param error: 错误信息
        """
        logger.error(f"WebSocket错误: {str(error)}")
        self._emit_error(f"WebSocket错误: {str(error)}")
    
    def _on_close(self, ws, close_status_code, close_msg):
        """
        WebSocket连接关闭的回调函数
        :param ws: WebSocket连接
        :param close_status_code: 关闭状态码
        :param close_msg: 关闭消息
        """
        logger.info(f"WebSocket连接已关闭: {close_status_code} {close_msg}")
        self.is_connected = False
        self._emit_disconnected()
    
    def send_audio(self, audio_data):
        """
        发送音频数据
        :param audio_data: 音频数据（字节数组）
        """
        if not self.is_connected or not self.ws:
            logger.warning("WebSocket未连接，无法发送音频数据")
            return
        
        try:
            # 将音频数据添加到缓冲区
            self.audio_buffer += audio_data
            
            # 按帧发送音频数据
            while len(self.audio_buffer) >= self.frame_size:
                # 取出一帧数据
                frame_data = self.audio_buffer[:self.frame_size]
                self.audio_buffer = self.audio_buffer[self.frame_size:]
                
                # 构建请求对象
                mapped_language = self._map_language(self.language)
                request = {
                    "header": {
                        "traceId": f"realtime_{self.sid}",
                        "appId": self.appid,
                        "bizId": "12345",
                        "status": 1 if self.frame_count > 0 else 0  # 0-第一帧，1-中间帧
                    },
                    "parameter": {
                        "engine": {
                            "wrec_param_language_name": mapped_language
                        }
                    },
                    "payload": {
                        "audio": {
                            "audio": base64.b64encode(frame_data).decode('utf-8')
                        }
                    }
                }
                
                # 发送数据
                self.ws.send(json.dumps(request))
                self.frame_count += 1
                
        except Exception as e:
            logger.error(f"发送音频数据失败: {str(e)}")
    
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
                mapped_language = self._map_language(self.language)
                request = {
                    "header": {
                        "traceId": f"realtime_{self.sid}",
                        "appId": self.appid,
                        "bizId": "12345",
                        "status": 2  # 2-最后一帧
                    },
                    "parameter": {
                        "engine": {
                            "wrec_param_language_name": mapped_language
                        }
                    },
                    "payload": {
                        "audio": {
                            "audio": base64.b64encode(self.audio_buffer).decode('utf-8')
                        }
                    }
                }
                self.ws.send(json.dumps(request))
                self.audio_buffer = b''
            
            logger.info("已发送结束信号")
            
        except Exception as e:
            logger.error(f"发送结束信号失败: {str(e)}")
    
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
        self.socketio.emit('transcription_connected', room=self.sid)
    
    def _emit_result(self, text, is_final, detected_language=None):
        """
        发送转写结果到前端
        :param text: 转写文本
        :param is_final: 是否是最终结果
        :param detected_language: 检测到的语言（可选）
        """
        self.socketio.emit('transcription_result', {
            'text': text,
            'is_final': is_final,
            'detected_language': detected_language
        }, room=self.sid)
    
    def _emit_error(self, error_message):
        """
        发送错误消息到前端
        :param error_message: 错误消息
        """
        self.socketio.emit('transcription_error', {
            'error': error_message
        }, room=self.sid)
    
    def _emit_disconnected(self):
        """
        发送连接断开事件到前端
        """
        self.socketio.emit('transcription_disconnected', room=self.sid)


def init_socketio_events(socketio):
    """
    初始化Socket.IO事件
    :param socketio: Socket.IO实例
    """
    @socketio.on('start_multilingual_transcription')
    def handle_start_transcription(data):
        """
        处理开始转写事件
        :param data: 事件数据，包含language字段
        """
        sid = request.sid
        language = data.get('language', 'zh')
        
        try:
            # 创建客户端（不需要API凭证）
            client = MultilingualRealtimeTranscriptionClient(sid, language, socketio)
            
            # 存储客户端
            clients[sid] = client
            
            logger.info(f"客户端 {sid} 开始多语种实时转写，语言: {language}")
            
        except Exception as e:
            logger.error(f"启动转写失败: {str(e)}")
            socketio.emit('transcription_error', {'error': f"启动转写失败: {str(e)}"}, room=sid)
    
    @socketio.on('multilingual_audio_data')
    def handle_audio_data(data):
        """
        处理音频数据事件
        :param data: 事件数据，包含audio字段（base64编码的音频数据）
        """
        sid = request.sid
        
        if sid not in clients:
            logger.warning(f"客户端 {sid} 未初始化转写服务")
            return
        
        try:
            # 获取音频数据
            audio_base64 = data.get('audio', '')
            if not audio_base64:
                return
            
            # 解码音频数据
            audio_bytes = base64.b64decode(audio_base64)
            
            # 发送到转写服务
            clients[sid].send_audio(audio_bytes)
            
        except Exception as e:
            logger.error(f"处理音频数据失败: {str(e)}")
    
    @socketio.on('stop_multilingual_transcription')
    def handle_stop_transcription():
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
            socketio.emit('transcription_stopped', room=sid)
            
            logger.info(f"客户端 {sid} 停止转写")
            
        except Exception as e:
            logger.error(f"停止转写失败: {str(e)}")
    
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


# 路由
@multilingual_bp.route('/multilingual-realtime')
def multilingual_realtime():
    """
    多语种实时转写页面
    """
    from flask import render_template
    return render_template('private/multilingual.html')


@multilingual_bp.route('/api/multilingual-realtime/languages')
def get_languages():
    """
    获取支持的语言列表
    """
    return jsonify(TRANSCRIPTION_LANGUAGES)


# 全局变量存储临时配置
_temp_multilingual_config = None

def get_multilingual_service_url():
    """
    获取多语种转写服务的WebSocket URL
    优先使用临时配置，如果没有则使用默认配置
    """
    if _temp_multilingual_config:
        return _temp_multilingual_config.url
    else:
        return get_service_url('multilingual_transcription')

@multilingual_bp.route('/api/multilingual-realtime/config')
def get_service_config():
    """
    获取多语种转写服务配置信息
    """
    from config import transcription_config

    # 如果有临时配置，使用临时配置；否则使用默认配置
    if _temp_multilingual_config:
        config = _temp_multilingual_config
    else:
        config = transcription_config.MULTILINGUAL
    
    return jsonify({
        'service_type': '私有化服务',
        'host': config.host,
        'port': config.port,
        'path': config.path,
        'protocol': config.protocol,
        'url': config.url,
        'base_url': config.base_url
    })


@multilingual_bp.route('/api/multilingual-realtime/config', methods=['POST'])
def update_service_config():
    """
    更新多语种转写服务配置
    """
    global _temp_multilingual_config
    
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
        _temp_multilingual_config = TempConfig(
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
                'host': _temp_multilingual_config.host,
                'port': _temp_multilingual_config.port,
                'path': _temp_multilingual_config.path,
                'protocol': _temp_multilingual_config.protocol,
                'url': _temp_multilingual_config.url,
                'base_url': _temp_multilingual_config.base_url
            }
        })
        
    except Exception as e:
        logger.error(f"更新服务配置失败: {str(e)}")
        return jsonify({'error': f'更新配置失败: {str(e)}'}), 500


class WebSocketTranscription:
    """使用WebSocket进行语音转写的类（文件上传版本）"""
    
    def __init__(self, file_path, language='cn', socketio=None, session_id=None):
        """初始化转写类
        
        Args:
            file_path: 音频文件路径
            language: 转写语言，默认为中文，可以是单个语言代码或以'|'分隔的多个语言代码
            socketio: Flask-SocketIO实例，用于向前端发送事件
            session_id: Socket.IO会话ID，用于区分不同用户
        """
        # 使用统一配置
        self.appid = "ast"  # 固定AppID
        self.file_path = file_path
        self.language = language
        # 使用统一配置获取服务地址
        self.ws_url = get_multilingual_service_url()  # 使用新的URL获取函数
        self.results = []
        # 存储识别到的语种
        self.detected_language = None
        # Socket.IO支持
        self.socketio = socketio
        self.session_id = session_id
        
        # 耗时统计相关变量
        self.start_time = None  # 开始推送文件的时间
        self.push_end_time = None  # 文件推送结束的时间
        self.first_result_time = None  # 首次返回结果的时间
        self.has_received_first_result = False  # 是否已收到首次结果
        
    def _create_url(self):
        """创建WebSocket连接URL"""
        # 直接返回WebSocket URL，不需要额外的鉴权参数
        return self.ws_url
    
    def _map_language(self, language):
        """将我们的语言代码映射到Java代码中使用的语言代码
        
        支持单个语言代码或以'|'分隔的多个语言代码
        """
        # 直接使用前端传入的语言代码，只对特殊情况进行映射
        language_map = {
            'cn': 'zh',  # 中文特殊映射
        }
        
        # 处理多语种情况（以'|'分隔的语言代码）
        if '|' in language:
            # 分割多个语言代码并映射每一个
            language_codes = language.split('|')
            # 确保每个语言代码都被正确映射
            mapped_codes = []
            for code in language_codes:
                code = code.strip()  # 移除可能的空格
                mapped_code = language_map.get(code, code)
                if mapped_code:  # 确保不添加空的语言代码
                    mapped_codes.append(mapped_code)
            # 重新以'|'连接，确保至少有一个有效的语言代码
            if mapped_codes:
                return '|'.join(mapped_codes)
            else:
                return 'zh'  # 默认返回中文
        else:
            # 单个语言代码的情况
            return language_map.get(language, language)  # 默认直接使用传入的语言代码
    
    def _on_message(self, ws, message):
        """收到websocket消息的回调"""
        try:
            response = json.loads(message)
            
            # 检查响应状态
            if response.get("header", {}).get("code", -1) != 0:
                print(f"转写错误: {response}")
                # 如果有Socket.IO支持，发送错误消息
                if self.socketio and self.session_id:
                    self.socketio.emit('transcription_error', {'error': f'转写错误: {response}'}, room=self.session_id)
                ws.close()
                return
                
            # 检查是否有结果
            payload = response.get("payload", {})
            result = payload.get("result", {})
            
            # 检查是否转写结束
            if response.get("header", {}).get("status") == 2:
                # 如果有Socket.IO支持，发送转写完成消息
                if self.socketio and self.session_id:
                    self.socketio.emit('transcription_stopped', room=self.session_id)
                ws.close()
            
            # 提取转写结果
            if result and "ws" in result and result["ws"]:
                # 记录首次返回结果的时间
                if not self.has_received_first_result:
                    self.first_result_time = time.time()
                    self.has_received_first_result = True
                    
                    # 计算并打印耗时
                    if self.start_time and self.push_end_time:
                        push_duration = (self.push_end_time - self.start_time) * 1000  # 转换为毫秒
                        first_result_duration = (self.first_result_time - self.start_time) * 1000  # 转换为毫秒
                        response_delay = (self.first_result_time - self.push_end_time) * 1000  # 推送结束到首次结果的延迟
                        
                        print(f"=== 文件上传转写耗时统计 ===")
                        print(f"文件推送耗时: {push_duration:.2f} ms")
                        print(f"首次结果总耗时: {first_result_duration:.2f} ms")
                        print(f"推送结束到首次结果延迟: {response_delay:.2f} ms")
                        print(f"========================")
                
                # 识别的语种
                current_language = None
                if len(result["ws"]) > 0 and len(result["ws"][0]["cw"]) > 0:
                    lg = result["ws"][0]["cw"][0].get("lg", "")
                    if lg:
                        current_language = lg
                        # 记录识别到的语种
                        self.detected_language = lg
                        if not self.results:  # 只在第一次输出语种
                            # 将语种代码转换为语言名称
                            language_name = TRANSCRIPTION_LANGUAGES.get(lg, lg)
                            # 如果有Socket.IO支持，发送检测到的语言
                            if self.socketio and self.session_id:
                                self.socketio.emit('transcription_result', {
                                    'detected_language': lg,
                                    'language_name': language_name,
                                    'is_final': False  # 语言检测不是最终结果
                                }, room=self.session_id)
                
                # 处理转写结果 - 支持中间结果和最终结果
                result_text = ""
                for ws_item in result["ws"]:
                    if "cw" in ws_item and ws_item["cw"]:
                        result_text += ws_item["cw"][0].get("w", "")
                
                if result_text:
                    # 判断是否为最终结果
                    is_final = result.get("msgtype") == "sentence"
                    
                    if is_final:
                        # 句子级别的最终结果
                        self.results.append(result_text)
                        print(f"最终转写结果: {result_text} (语言: {current_language})")
                    else:
                        # 词级别的中间结果
                        print(f"中间转写结果: {result_text} (语言: {current_language})")
                    
                    # 如果有Socket.IO支持，实时发送转写结果，使用当前句子的语言
                    if self.socketio and self.session_id:
                        self.socketio.emit('transcription_result', {
                            'text': result_text,
                            'is_final': is_final,
                            'detected_language': current_language or self.detected_language
                        }, room=self.session_id)
        except Exception as e:
            print(f"处理消息时出错: {e}")
            print(f"原始消息: {message}")
            ws.close()
    
    def _on_error(self, ws, error):
        """websocket错误的回调"""
        print(f"转写错误: {error}")
    
    def _on_close(self, ws, close_status_code, close_msg):
        """websocket关闭的回调"""
        print("转写连接已关闭")
    
    def _on_open(self, ws):
        """websocket连接建立的回调"""
        print("转写连接已建立")
        
        # 记录开始推送文件的时间
        self.start_time = time.time()
        print(f"开始推送文件: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.start_time))}")
        
        # 映射语言参数
        mapped_language = self._map_language(self.language)
        print(f"原始语言参数: {self.language}")
        print(f"映射后的语言参数: {mapped_language}")
        
        # 构建请求对象，参考Java代码的格式
        request = {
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
                    "audio": ""
                }
            }
        }
        print(f"WebSocket请求参数: {json.dumps(request, ensure_ascii=False)}")
        print(f"语言参数: {mapped_language}")
        
        # 如果是多语言参数，打印每个语言代码
        if '|' in mapped_language:
            language_codes = mapped_language.split('|')
            print(f"多语言参数解析: {language_codes}")
            for code in language_codes:
                language_name = TRANSCRIPTION_LANGUAGES.get(code, '未知')
                print(f"语言代码 {code}: {language_name}")
        
        # 读取音频文件
        with open(self.file_path, 'rb') as f:
            audio_data = f.read()
        
        # 发送音频数据
        frameSize = 1280  # 每一帧音频的大小，与Java代码保持一致
        interval = 0.04  # 发送音频间隔(单位:s)
        
        # 发送音频
        loop = (len(audio_data) - 1) // frameSize + 1
        for i in range(loop):
            start = i * frameSize
            audioLen = min(len(audio_data) - start, frameSize)
            chunk = audio_data[start:start + audioLen]
            
            # 设置帧状态
            if i == 0:
                request["header"]["status"] = 0  # 第一帧
            elif i == loop - 1:
                request["header"]["status"] = 2  # 最后一帧
            else:
                request["header"]["status"] = 1  # 中间帧
            
            # 更新音频数据
            request["payload"]["audio"]["audio"] = base64.b64encode(chunk).decode('utf-8')
            
            # 发送数据
            ws.send(json.dumps(request))
            
            # 模拟音频的间隔
            if i < loop - 1:  # 不是最后一帧音频
                time.sleep(interval)
        
        # 记录文件推送结束的时间
        self.push_end_time = time.time()
        push_duration = (self.push_end_time - self.start_time) * 1000  # 转换为毫秒
        print(f"文件推送结束: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.push_end_time))}")
        print(f"文件推送耗时: {push_duration:.2f} ms")
    
    def transcribe(self):
        """执行转写"""
        try:
            # 创建WebSocket URL
            url = self._create_url()
            print(f"连接到转写服务: {url}")
            
            # 创建websocket连接
            ws = websocket.WebSocketApp(url,
                                      on_message=self._on_message,
                                      on_error=self._on_error,
                                      on_close=self._on_close)
            ws.on_open = self._on_open
            
            # 运行websocket连接，禁用SSL证书验证
            ws.run_forever(sslopt={"cert_reqs": 0, "check_hostname": False})
            
            # 返回转写结果，包含识别到的语种和所有句子结果
            result = {
                'success': True,
                'text': ''.join(self.results),  # 保留完整文本
                'results': self.results,  # 添加句子结果数组
                'detected_language': self.detected_language
            }
            
            # 如果识别到语种，添加对应的语言名称
            if self.detected_language:
                result['language_name'] = TRANSCRIPTION_LANGUAGES.get(self.detected_language, '未知语言')
                
            return result
        except Exception as e:
            print(f"转写过程中出错: {e}")
            return {
                'error': f'转写失败: {str(e)}'
            }


def get_credentials(service_type):
    """从环境变量获取API凭证
    
    Args:
        service_type: 服务类型，'transcribe'或'synthesize'
        
    Returns:
        包含API凭证的字典
    """
    if service_type == 'transcribe':
        return {
            'appid': os.environ.get('TRANSCRIBE_APPID', ''),
            'secret_key': os.environ.get('TRANSCRIBE_SECRET_KEY', '')
        }
    else:
        return {}


@multilingual_bp.route('/api/languages', methods=['GET'])
def get_languages_list():
    """获取支持的语言列表"""
    return jsonify(TRANSCRIPTION_LANGUAGES)


@multilingual_bp.route('/api/transcribe', methods=['POST'])
def transcribe():
    """处理语音转写请求"""
    try:
        # 检查是否有文件上传
        if 'audio' not in request.files:
            return jsonify({'error': '没有上传音频文件'}), 400
            
        audio_file = request.files['audio']
        if audio_file.filename == '':
            return jsonify({'error': '没有选择音频文件'}), 400
        
        # 获取语言参数，支持多语种格式（以'|'分隔）
        language = request.form.get('language', 'cn')
        print(f"[多语种转写] 请求语言参数: {language}")
        
        # 如果是多语言参数，打印每个语言代码
        if '|' in language:
            language_codes = language.split('|')
            print(f"[多语种转写] 多语言参数解析: {language_codes}")
            for code in language_codes:
                language_name = TRANSCRIPTION_LANGUAGES.get(code, '未知')
                print(f"[多语种转写] 语言代码 {code}: {language_name}")
        
        # 保存上传的文件
        temp_dir = tempfile.mkdtemp()
        original_file_path = os.path.join(temp_dir, audio_file.filename)
        audio_file.save(original_file_path)
        
        # 音频格式转换
        converted_file_path = original_file_path
        conversion_error = None
        
        # 检查是否需要转换音频格式
        if not AudioConverter.is_wav_or_pcm(original_file_path):
            print(f"[多语种转写] 检测到非WAV/PCM格式，开始转换: {audio_file.filename}")
            converted_file_path, conversion_error = AudioConverter.convert_to_wav(original_file_path)
            
            if conversion_error:
                print(f"[多语种转写] 音频转换失败: {conversion_error}")
                # 清理临时文件
                try:
                    os.remove(original_file_path)
                    os.rmdir(temp_dir)
                except:
                    pass
                return jsonify({'error': f'音频格式转换失败: {conversion_error}'}), 400
            else:
                print(f"[多语种转写] 音频转换成功: {converted_file_path}")
        else:
            print(f"[多语种转写] 音频格式无需转换: {audio_file.filename}")
        
        # 获取当前的Socket.IO会话ID（如果有）
        session_id = request.sid if hasattr(request, 'sid') else None
        
        # 从Flask应用上下文中获取Socket.IO实例
        from flask import current_app
        socketio = current_app.extensions.get('socketio')
        
        # 使用新的WebSocket方式进行转写，不需要API凭证
        print(f"[多语种转写] 创建转写实例，语言参数: {language}")
        transcription = WebSocketTranscription(converted_file_path, language, socketio, session_id)
        result = transcription.transcribe()
        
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
            print(f"[多语种转写] 清理临时文件失败: {e}")
            pass
            
        if 'error' in result:
            return jsonify({'error': result['error']}), 500
            
        return jsonify(result)
            
    except Exception as e:
        print(f"转写处理错误: {e}")
        return jsonify({'error': f'处理请求时出错: {str(e)}'}), 500


@multilingual_bp.route('/multilingual')
def multilingual():
    """渲染多语种转写页面"""
    from flask import render_template
    return render_template('private/multilingual.html')