# -*- coding: utf-8 -*-

"""
实时转写模块
提供实时语音转写功能的API类和路由

主要功能：
1. 连接讯飞实时转写WebSocket服务
2. 处理前端发送的音频数据
3. 实时返回转写结果
4. 管理WebSocket连接生命周期

依赖：
- websocket-client: WebSocket客户端库
- flask-socketio: Socket.IO支持
- 讯飞实时转写API
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import struct
import threading
import time
from urllib.parse import quote

import websocket
from config import get_api_credentials, get_service_url
from dotenv import load_dotenv
from flask import Blueprint, jsonify, render_template, request
from flask_socketio import SocketIO, disconnect, emit

# 加载环境变量配置文件
load_dotenv()

# 创建Flask蓝图，用于注册路由
realtime_bp = Blueprint('realtime', __name__)

# 配置日志记录器
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class RealtimeTranscriptionClient:
    """
    实时转写客户端类
    
    负责与讯飞实时转写WebSocket服务进行通信，包括：
    - 建立WebSocket连接
    - 发送音频数据
    - 接收转写结果
    - 处理连接状态管理
    """
    
    def __init__(self, app_id, api_key, socketio_instance, session_id, params=None):
        """
        初始化实时转写客户端
        
        Args:
            app_id (str): 讯飞开放平台应用ID
            api_key (str): 讯飞开放平台API密钥
            socketio_instance: Flask-SocketIO实例，用于向前端发送事件
            session_id (str): 客户端会话ID，用于区分不同用户
            params (dict): 可选参数 (lang, pd, vadMdn, roleType, punc)
        """
        self.app_id = app_id
        self.api_key = api_key
        self.socketio = socketio_instance
        self.session_id = session_id
        self.params = params or {}
        self.ws = None  # WebSocket连接对象
        self.is_connected = False  # 连接状态标志
        self.recv_thread = None  # 接收消息的线程
        self.end_tag = '{"end": true}'  # 结束信号标识
        self.audio_frame_count = 0
        self.audio_byte_count = 0
        
    def connect(self):
        """
        连接到讯飞实时转写服务
        
        实现步骤：
        1. 生成时间戳和签名
        2. 构建WebSocket URL
        3. 建立WebSocket连接
        4. 启动消息接收线程
        
        Returns:
            bool: 连接是否成功
        """
        try:
            # 构建WebSocket连接URL - 参考realtime_ws_server.py的实现
            base_url = get_service_url('realtime')
            
            # 生成时间戳（秒级）
            ts = str(int(time.time()))
            
            # 生成签名字符串：MD5(appid + ts)
            tt = (self.app_id + ts).encode('utf-8')
            md5 = hashlib.md5()
            md5.update(tt)
            base_string = md5.hexdigest()
            base_string = bytes(base_string, encoding='utf-8')

            # 使用HMAC-SHA1算法生成签名
            api_key = self.api_key.encode('utf-8')
            signa = hmac.new(api_key, base_string, hashlib.sha1).digest()
            signa = base64.b64encode(signa)
            signa = str(signa, 'utf-8')

            # 构建完整的WebSocket URL
            url = base_url + "?appid=" + self.app_id + "&ts=" + ts + "&signa=" + quote(signa)
            
            # 添加可选参数
            if self.params.get('lang'):
                url += "&lang=" + self.params['lang']
            if self.params.get('pd'):
                url += "&pd=" + self.params['pd']
            if self.params.get('vadMdn'):
                url += "&vadMdn=" + self.params['vadMdn']
            if self.params.get('roleType'):
                url += "&roleType=" + self.params['roleType']
            if self.params.get('punc'):
                url += "&punc=" + self.params['punc']
            
            logger.info(f"连接到讯飞实时转写服务: {url}")
            
            # 创建WebSocket连接
            self.ws = websocket.create_connection(url)
            self.is_connected = True
            
            # 启动接收消息的后台线程
            self.recv_thread = threading.Thread(target=self._recv_loop)
            self.recv_thread.daemon = True  # 设置为守护线程，主程序退出时自动结束
            self.recv_thread.start()
            
            logger.info("成功连接到讯飞实时转写服务")
            return True
            
        except Exception as e:
            logger.error(f"连接讯飞实时转写服务失败: {str(e)}")
            self._emit_error(f"连接失败: {str(e)}")
            return False
    
    def send_audio(self, audio_data):
        """
        发送音频数据到讯飞服务器
        
        Args:
            audio_data (bytes): PCM格式的音频数据
            
        Returns:
            bool: 发送是否成功
        """
        if self.ws and self.is_connected:
            try:
                logger.info(f"准备发送音频数据，大小: {len(audio_data)} bytes")
                # 直接发送二进制音频数据
                self.ws.send(audio_data)
                self.audio_frame_count += 1
                self.audio_byte_count += len(audio_data)
                if self.audio_frame_count == 1 or self.audio_frame_count % 50 == 0:
                    peak, rms = self._audio_level(audio_data)
                    logger.info(
                        "实时转写已转发音频 frame=%s bytes=%s total_bytes=%s peak=%s rms=%.1f",
                        self.audio_frame_count,
                        len(audio_data),
                        self.audio_byte_count,
                        peak,
                        rms,
                    )
                return True
            except Exception as e:
                logger.error(f"发送音频数据失败: {str(e)}")
                self._emit_error(f"发送音频失败: {str(e)}")
                return False
        else:
            logger.warning("WebSocket未连接，无法发送音频数据")
            return False

    def _audio_level(self, audio_data):
        """Return peak and RMS for little-endian 16-bit PCM."""
        if len(audio_data) < 2:
            return 0, 0.0
        count = len(audio_data) // 2
        peak = 0
        total = 0
        for (sample,) in struct.iter_unpack('<h', audio_data[:count * 2]):
            abs_sample = abs(sample)
            if abs_sample > peak:
                peak = abs_sample
            total += sample * sample
        return peak, (total / count) ** 0.5
    
    def send_end_signal(self):
        """
        发送结束信号，通知服务器停止转写
        
        Returns:
            bool: 发送是否成功
        """
        if self.ws and self.is_connected:
            try:
                # 发送JSON格式的结束标识
                self.ws.send(bytes(self.end_tag.encode('utf-8')))
                logger.info("发送结束信号成功")
                return True
            except Exception as e:
                logger.error(f"发送结束信号失败: {str(e)}")
                return False
        return False
    
    def _recv_loop(self):
        """
        消息接收循环（在后台线程中运行）
        
        持续监听WebSocket消息，包括：
        - 握手确认消息
        - 转写结果消息
        - 错误消息
        """
        try:
            logger.info("开始接收消息循环")
            while self.is_connected and self.ws:
                try:
                    # 接收WebSocket消息
                    result = self.ws.recv()
                    if not result:
                        logger.info("接收到空结果，连接可能已断开")
                        break
                    
                    logger.info(f"收到原始消息: {result}")
                    
                    # 解析JSON格式的消息
                    result_dict = json.loads(result)
                    logger.info(f"解析后的消息: {result_dict}")
                    
                    # 处理不同类型的消息
                    self._handle_result(result_dict)
                    
                except websocket.WebSocketConnectionClosedException:
                    logger.info("WebSocket连接已关闭")
                    break
                except json.JSONDecodeError as e:
                    logger.error(f"JSON解析失败: {str(e)}")
                    logger.error(f"原始数据: {result}")
                    continue
                except Exception as e:
                    logger.error(f"接收消息时发生错误: {str(e)}")
                    break
                    
        except Exception as e:
            logger.error(f"接收循环发生错误: {str(e)}")
        finally:
            # 清理连接状态
            self.is_connected = False
            logger.info("接收循环结束")
            self._emit_disconnected()
    
    def _handle_result(self, result_dict):
        """
        处理服务器返回的消息
        
        Args:
            result_dict (dict): 解析后的JSON消息
            
        消息类型：
        - started: 握手成功
        - result: 转写结果
        - error: 错误信息
        """
        try:
            action = result_dict.get("action")
            
            if action == "started":
                # 握手成功，连接建立
                logger.info("握手成功")
                self._emit_connected()
                
            elif action == "result":
                # 处理转写结果 - 参考realtime_ws_server.py的实现
                data_str = result_dict.get("data", "")
                if data_str:
                    try:
                        # 解析转写数据的JSON结构
                        data = json.loads(data_str)
                        
                        # 提取转写文本：data.cn.st.rt[].ws[].cw[].w
                        rt = data["cn"]["st"]["rt"]
                        text = ''
                        for item in rt:
                            for ws in item["ws"]:
                                text += ws["cw"][0]["w"]
                        
                        # 判断是否为最终结果
                        # type="0"表示最终结果，type="1"表示中间结果
                        is_final = data["cn"]["st"]["type"] == "0"
                        
                        logger.info(f"转写结果: {text} (final: {is_final})")
                        self._emit_result(text, is_final)
                    except (json.JSONDecodeError, KeyError) as e:
                        logger.error(f"解析转写结果失败: {str(e)}")
                        logger.error(f"原始数据: {data_str}")
                
            elif action == "error":
                # 处理错误消息
                error_msg = result_dict.get("desc", "未知错误")
                logger.error(f"转写错误: {error_msg}")
                self._emit_error(error_msg)
                self.close()
                
        except Exception as e:
            logger.error(f"处理结果时发生错误: {str(e)}")
    
    def _emit_connected(self):
        """向前端发送连接成功事件"""
        if self.socketio:
            self.socketio.emit('transcription_connected', room=self.session_id)
    
    def _emit_result(self, text, is_final=True):
        """
        向前端发送转写结果事件
        
        Args:
            text (str): 转写文本
            is_final (bool): 是否为最终结果
        """
        if self.socketio:
            self.socketio.emit('transcription_result', {
                'text': text,
                'is_final': is_final
            }, room=self.session_id)
    
    def _emit_error(self, error_msg):
        """
        向前端发送错误事件
        
        Args:
            error_msg (str): 错误消息
        """
        if self.socketio:
            self.socketio.emit('transcription_error', {'error': error_msg}, room=self.session_id)
    
    def _emit_disconnected(self):
        """向前端发送断开连接事件"""
        if self.socketio:
            self.socketio.emit('transcription_disconnected', room=self.session_id)
    
    def close(self):
        """
        关闭WebSocket连接和清理资源
        """
        self.is_connected = False
        if self.ws:
            try:
                self.ws.close()
                logger.info("WebSocket连接已关闭")
            except Exception as e:
                logger.error(f"关闭WebSocket连接时发生错误: {str(e)}")
        
        # 等待接收线程结束
        if self.recv_thread and self.recv_thread.is_alive():
            self.recv_thread.join(timeout=1)


# 全局变量：存储活跃的转写客户端实例
# key: session_id, value: RealtimeTranscriptionClient实例
active_clients = {}


def init_socketio_events(socketio):
    """
    初始化SocketIO事件处理器
    
    注册以下事件：
    - start_transcription: 开始转写
    - audio_data: 音频数据
    - stop_transcription: 停止转写
    - disconnect: 客户端断开连接
    
    Args:
        socketio: Flask-SocketIO实例
    """
    
    @socketio.on('start_transcription')
    def handle_start_transcription(data):
        """
        处理开始实时转写请求
        
        流程：
        1. 获取API凭证
        2. 创建转写客户端
        3. 建立WebSocket连接
        4. 存储客户端实例
        """
        try:
            session_id = request.sid
            logger.info(f"开始转写，会话ID: {session_id}")
            
            # 从环境变量获取实时转写API凭证
            app_id = os.getenv('RTASR_APPID')
            api_key = os.getenv('RTASR_API_KEY')
            
            # 获取前端传递的参数
            params = {
                'lang': data.get('lang', 'cn'),
                'pd': data.get('pd', ''),
                'vadMdn': data.get('vadMdn', '1'),
                'roleType': data.get('roleType', '0'),
                'punc': data.get('punc', '1')
            }
            
            # 允许页面高级参数覆盖鉴权配置
            if data.get('appId'):
                app_id = data.get('appId')
            if data.get('apiKey'):
                api_key = data.get('apiKey')
            
            if not app_id or not api_key:
                logger.error("API凭证未配置")
                emit('transcription_error', {'error': '请在.env文件中配置RTASR_APPID和RTASR_API_KEY，或在界面输入APPID'})
                return
            
            logger.info(f"使用API凭证 - APPID: {app_id}, API_KEY: {api_key[:10]}...")
            logger.info(f"转写参数: {params}")
            
            # 创建转写客户端实例
            client = RealtimeTranscriptionClient(app_id, api_key, socketio, session_id, params)
            
            # 尝试连接到讯飞服务
            if client.connect():
                # 连接成功，存储客户端实例
                active_clients[session_id] = client
                logger.info(f"转写客户端创建成功，会话ID: {session_id}")
            else:
                emit('transcription_error', {'error': '连接转写服务失败'})
                
        except Exception as e:
            logger.error(f"开始转写时发生错误: {str(e)}")
            emit('transcription_error', {'error': f'启动转写失败: {str(e)}'})
    
    @socketio.on('audio_data')
    def handle_audio_data(data):
        """
        处理前端发送的音频数据
        
        数据格式：
        {
            'audio': 'base64编码的音频数据',
            'format': 'pcm',
            'sample_rate': 16000,
            'channels': 1,
            'bit_depth': 16
        }
        """
        try:
            session_id = request.sid
            client = active_clients.get(session_id)
            
            # 提取音频数据和格式信息
            audio_base64 = data.get('audio', '')
            audio_format = data.get('format', 'unknown')
            sample_rate = data.get('sample_rate', 16000)
            channels = data.get('channels', 1)
            bit_depth = data.get('bit_depth', 16)
            
            logger.info(f"收到音频数据 - 会话ID: {session_id}, 格式: {audio_format}, 采样率: {sample_rate}, 声道: {channels}, 位深: {bit_depth}")
            
            if not audio_base64:
                logger.warning("收到空的音频数据")
                return
            
            if client and client.is_connected:
                # 解码base64编码的音频数据
                audio_bytes = base64.b64decode(audio_base64)
                logger.info(f"解码后音频数据大小: {len(audio_bytes)} bytes")
                
                # 发送音频数据到讯飞服务器
                success = client.send_audio(audio_bytes)
                if success:
                    logger.debug(f"成功发送 {len(audio_bytes)} 字节音频数据到讯飞服务器")
                else:
                    logger.error("发送音频数据到讯飞服务器失败")
            else:
                logger.warning(f"转写服务未连接或客户端不存在，会话ID: {session_id}")
                emit('transcription_error', {'error': '转写服务未连接'})
                
        except Exception as e:
            logger.error(f"处理音频数据时发生错误: {str(e)}")
            emit('transcription_error', {'error': f'处理音频失败: {str(e)}'})
    
    @socketio.on('stop_transcription')
    def handle_stop_transcription():
        """
        处理停止转写请求
        
        流程：
        1. 发送结束信号到讯飞服务器
        2. 关闭WebSocket连接
        3. 清理客户端实例
        """
        try:
            session_id = request.sid
            client = active_clients.get(session_id)
            
            if client:
                # 发送结束信号
                client.send_end_signal()
                logger.info(f"转写已停止，会话ID: {session_id}")
                emit('transcription_stopped')

                def cleanup():
                    current = active_clients.get(session_id)
                    if current is client:
                        current.close()
                        active_clients.pop(session_id, None)

                threading.Timer(8, cleanup).start()
            
        except Exception as e:
            logger.error(f"停止转写时发生错误: {str(e)}")
            emit('transcription_error', {'error': f'停止转写失败: {str(e)}'})
    
    @socketio.on('disconnect')
    def handle_disconnect():
        """
        处理客户端断开连接事件
        
        自动清理相关资源，防止内存泄漏
        """
        try:
            session_id = request.sid
            client = active_clients.get(session_id)
            
            if client:
                # 关闭转写客户端连接
                client.close()
                # 从活跃客户端列表中移除
                del active_clients[session_id]
                logger.info(f"客户端断开连接，会话ID: {session_id}")
                
        except Exception as e:
            logger.error(f"处理断开连接时发生错误: {str(e)}")


# ==================== 路由定义 ====================

@realtime_bp.route('/realtime')
def realtime():
    """
    实时转写页面路由

    Returns:
        渲染的HTML页面
    """
    from config import ui_config
    return render_template('online/realtime.html',
                         show_global_api_config=ui_config.SHOW_GLOBAL_API_CONFIG)


@realtime_bp.route('/api/realtime/languages')
def get_supported_languages():
    """
    获取支持的语言列表API
    
    Returns:
        JSON格式的语言列表
    """
    languages = [
        {'code': 'zh_cn', 'name': '中文（普通话）'},
        {'code': 'en_us', 'name': 'English (US)'},
        {'code': 'ja_jp', 'name': '日本語'},
        {'code': 'ko_kr', 'name': '한국어'},
        {'code': 'ru_ru', 'name': 'Русский'},
        {'code': 'fr_fr', 'name': 'Français'},
        {'code': 'es_es', 'name': 'Español'}
    ]
    return jsonify(languages)


@realtime_bp.route('/api/realtime/credentials', methods=['GET'])
def get_realtime_credentials():
    """
    获取实时转写API凭证
    
    用于前端验证API配置是否正确
    
    Returns:
        JSON格式的API凭证信息
    """
    try:
        credentials = {
            'appid': os.getenv('RTASR_APPID', ''),
            'api_key': os.getenv('RTASR_API_KEY', '')
        }
        return jsonify(credentials)
    except Exception as e:
        logger.error(f"获取实时转写凭证失败: {str(e)}")
        return jsonify({'error': '获取凭证失败'}), 500
