# -*- coding: utf-8 -*-
"""
实时转写模块 (AST)
基于讯飞实时转写WebSocket接口实现

主要功能：
1. 连接讯飞实时转写WebSocket服务 (ws://ip:port/tuling/ast/v3)
2. 处理前端发送的音频数据（文件上传和实时录音）
3. 实时返回转写结果
4. 管理WebSocket连接生命周期

接口协议：
- 首帧：status=0，携带业务标识与引擎参数
- 中间帧：status=1，持续上传音频分片
- 末帧：status=2，通常携带最后一段音频
"""

import base64
import json
import logging
import threading
import time
import uuid
from io import BytesIO

import websocket
from flask import Blueprint, jsonify, render_template, request
from flask_socketio import SocketIO, disconnect, emit

# 创建Flask蓝图
realtime_ast_bp = Blueprint('realtime_ast', __name__)

# 配置日志
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class RealtimeASTClient:
    """
    实时转写客户端类
    基于讯飞实时转写WebSocket接口实现
    """
    
    def __init__(self, server_config, session_id, socketio_instance):
        self.server_config = server_config
        self.session_id = session_id
        self.socketio = socketio_instance
        
        # WebSocket连接
        self.ws = None
        self.is_connected = False
        self.is_finished = False
        
        # 音频处理参数
        self.chunk_size = 1600  # 音频分片大小
        self.sample_rate = 16000  # 采样率
        
        # 转写参数
        self.trace_id = f"ast_{uuid.uuid4().hex[:12]}"
        self.app_id = "10001"
        self.biz_id = "10001"
        
        # 结果收集
        self.transcription_result = ""
        self.segment_results = []
        
    def connect(self):
        """
        建立WebSocket连接
        """
        try:
            # 构建连接URL
            server_ip = self.server_config.get('ip', '127.0.0.1')
            server_port = self.server_config.get('port', '9992')
            connection_url = f"ws://{server_ip}:{server_port}/tuling/ast/v3"
            
            logger.info(f"连接实时转写服务: {connection_url}")
            
            # 创建WebSocket连接
            self.ws = websocket.create_connection(connection_url)
            self.is_connected = True
            
            # 启动接收线程
            recv_thread = threading.Thread(target=self._recv_loop)
            recv_thread.daemon = True
            recv_thread.start()
            
            # 通知前端连接成功
            self._emit_connected()
            
            return True
            
        except Exception as e:
            logger.error(f"连接失败: {str(e)}")
            self._emit_error(f"连接失败: {str(e)}")
            return False
    
    def send_audio_file(self, audio_data, hot_words=None):
        """
        发送音频文件进行转写
        """
        if not self.is_connected or not self.ws:
            self._emit_error("WebSocket未连接")
            return
        
        try:
            # 分割音频数据
            audio_chunks = self._split_audio(audio_data)
            
            if not audio_chunks:
                # 空音频处理
                self._send_empty_audio(hot_words)
                return
            
            # 发送音频分片
            for index, chunk in enumerate(audio_chunks):
                if self.is_finished:
                    break
                    
                if index == 0:
                    # 首帧
                    self._send_first_frame(chunk, hot_words)
                elif index == len(audio_chunks) - 1:
                    # 末帧
                    self._send_last_frame(chunk)
                else:
                    # 中间帧
                    self._send_middle_frame(chunk)
                
                # 帧同步 - 模拟实时发送
                time.sleep(self.chunk_size / (self.sample_rate * 2))
                
        except Exception as e:
            logger.error(f"发送音频失败: {str(e)}")
            self._emit_error(f"发送音频失败: {str(e)}")
    
    def send_realtime_audio(self, audio_chunk, is_first=False, is_last=False, hot_words=None):
        """
        发送实时录音音频块
        """
        if not self.is_connected or not self.ws:
            self._emit_error("WebSocket未连接")
            return
        
        try:
            if is_first:
                self._send_first_frame(audio_chunk, hot_words)
            elif is_last:
                self._send_last_frame(audio_chunk)
            else:
                self._send_middle_frame(audio_chunk)
                
        except Exception as e:
            logger.error(f"发送实时音频失败: {str(e)}")
            self._emit_error(f"发送实时音频失败: {str(e)}")
    
    def _split_audio(self, audio_data):
        """
        分割音频数据为固定大小的块
        """
        chunks = []
        
        # 跳过WAV文件头（如果存在）
        if audio_data[:4] == b'RIFF':
            audio_data = audio_data[44:]
        
        # 按chunk_size分割
        for i in range(0, len(audio_data), self.chunk_size):
            chunk = audio_data[i:i + self.chunk_size]
            chunks.append(chunk)
        
        return chunks
    
    def _send_first_frame(self, audio_chunk, hot_words=None):
        """
        发送首帧
        """
        header = {
            "traceId": self.trace_id,
            "appId": self.app_id,
            "bizId": self.biz_id,
            "status": 0
        }
        
        payload = {
            "audio": {
                "audio": base64.b64encode(audio_chunk).decode('utf-8')
            }
        }
        
        # 添加热词（如果有）
        if hot_words:
            payload["text"] = {"text": hot_words}
        
        param = {
            "header": header,
            "parameter": {"engine": {}},
            "payload": payload
        }
        
        self.ws.send(json.dumps(param))
        logger.info("发送首帧")
    
    def _send_middle_frame(self, audio_chunk):
        """
        发送中间帧
        """
        header = {
            "traceId": self.trace_id,
            "appId": self.app_id,
            "bizId": self.biz_id,
            "status": 1
        }
        
        param = {
            "header": header,
            "parameter": {"engine": {}},
            "payload": {
                "audio": {
                    "audio": base64.b64encode(audio_chunk).decode('utf-8')
                }
            }
        }
        
        self.ws.send(json.dumps(param))
    
    def _send_last_frame(self, audio_chunk):
        """
        发送末帧
        """
        header = {
            "traceId": self.trace_id,
            "appId": self.app_id,
            "bizId": self.biz_id,
            "status": 2
        }
        
        param = {
            "header": header,
            "parameter": {"engine": {}},
            "payload": {
                "audio": {
                    "audio": base64.b64encode(audio_chunk).decode('utf-8')
                }
            }
        }
        
        self.ws.send(json.dumps(param))
        logger.info("发送末帧")
    
    def _send_empty_audio(self, hot_words=None):
        """
        发送空音频（首帧+末帧）
        """
        # 空音频首帧
        header = {
            "traceId": self.trace_id,
            "appId": self.app_id,
            "bizId": self.biz_id,
            "status": 0
        }
        
        payload = {"audio": {"audio": ""}}
        if hot_words:
            payload["text"] = {"text": hot_words}
        
        param = {
            "header": header,
            "parameter": {"engine": {}},
            "payload": payload
        }
        
        self.ws.send(json.dumps(param))
        
        # 空音频末帧
        header["status"] = 2
        param = {
            "header": header,
            "parameter": {"engine": {}},
            "payload": {"audio": {"audio": ""}}
        }
        
        self.ws.send(json.dumps(param))
        logger.info("发送空音频帧")
    
    def _recv_loop(self):
        """
        接收消息循环
        """
        try:
            while self.is_connected and self.ws:
                try:
                    response = self.ws.recv()
                    if response:
                        self._handle_response(response)
                        
                except websocket.WebSocketTimeoutException:
                    continue
                except Exception as e:
                    logger.error(f"接收消息错误: {str(e)}")
                    break
                    
        except Exception as e:
            logger.error(f"接收循环错误: {str(e)}")
        finally:
            self.is_connected = False
            self._emit_disconnected()
    
    def _handle_response(self, response):
        """
        处理服务器响应
        """
        try:
            logger.info(f"收到响应: {response}")
            
            if '"code":0' not in response:
                logger.error(f"服务器返回错误: {response}")
                self._emit_error(f"服务器错误: {response}")
                return
            
            response_json = json.loads(response)
            
            # 检查是否有转写结果
            if "payload" in response_json and "result" in response_json["payload"]:
                result = response_json["payload"]["result"]
                self._process_transcription_result(result)
                
                # 检查是否是最终结果
                if result.get("ls") == True:
                    self.is_finished = True
                    self._emit_final_result()
                    
        except json.JSONDecodeError as e:
            logger.error(f"JSON解析错误: {str(e)}")
        except Exception as e:
            logger.error(f"处理响应错误: {str(e)}")
    
    def _process_transcription_result(self, result):
        """
        处理转写结果
        """
        try:
            if "ws" not in result:
                return
            
            # 提取文本内容
            sentence = ""
            for ws_item in result["ws"]:
                if "cw" in ws_item:
                    for cw_item in ws_item["cw"]:
                        if "w" in cw_item:
                            sentence += cw_item["w"]
            
            if sentence.strip():
                # 构建结果对象
                segment_result = {
                    "text": sentence,
                    "segId": result.get("segId", 0),
                    "bg": result.get("bg", 0),
                    "ed": result.get("ed", 0),
                    "is_final": result.get("ls", False)
                }
                
                # 发送实时结果
                self._emit_segment_result(segment_result)
                
                # 收集完整文本
                if result.get("ls", False):
                    # 句子结束，添加到结果列表
                    self.segment_results.append(segment_result)
                    if any(punct in sentence for punct in ['。', '！', '？', '.', '!', '?']):
                        self.transcription_result += sentence + "\n"
                    else:
                        self.transcription_result += sentence
                
        except Exception as e:
            logger.error(f"处理转写结果错误: {str(e)}")
    
    def _emit_connected(self):
        """
        发送连接成功事件
        """
        self.socketio.emit('ast_connected', {
            'session_id': self.session_id,
            'trace_id': self.trace_id
        }, room=self.session_id)
    
    def _emit_segment_result(self, result):
        """
        发送分段结果
        """
        self.socketio.emit('ast_segment_result', {
            'session_id': self.session_id,
            'result': result
        }, room=self.session_id)
    
    def _emit_final_result(self):
        """
        发送最终结果
        """
        self.socketio.emit('ast_final_result', {
            'session_id': self.session_id,
            'full_text': self.transcription_result,
            'segments': self.segment_results
        }, room=self.session_id)
    
    def _emit_error(self, error_msg):
        """
        发送错误事件
        """
        self.socketio.emit('ast_error', {
            'session_id': self.session_id,
            'error': error_msg
        }, room=self.session_id)
    
    def _emit_disconnected(self):
        """
        发送断开连接事件
        """
        self.socketio.emit('ast_disconnected', {
            'session_id': self.session_id
        }, room=self.session_id)
    
    def close(self):
        """
        关闭连接
        """
        self.is_connected = False
        self.is_finished = True
        
        if self.ws:
            try:
                self.ws.close()
            except Exception as e:
                logger.error(f"关闭WebSocket连接错误: {str(e)}")
            finally:
                self.ws = None


# 活跃的客户端连接
active_ast_clients = {}


def init_ast_socketio_events(socketio):
    """
    初始化Socket.IO事件处理
    """
    
    @socketio.on('join_ast_session')
    def handle_join_session(data):
        """
        加入转写会话
        """
        session_id = data.get('session_id')
        if session_id:
            from flask_socketio import join_room
            join_room(session_id)
            logger.info(f"客户端加入AST会话: {session_id}")
    
    @socketio.on('start_ast_transcription')
    def handle_start_transcription(data):
        """
        开始转写
        """
        try:
            session_id = data.get('session_id')
            server_config = data.get('server_config', {})
            
            if not session_id:
                emit('ast_error', {'error': '缺少session_id'})
                return
            
            # 创建客户端实例
            client = RealtimeASTClient(server_config, session_id, socketio)
            
            # 建立连接
            if client.connect():
                active_ast_clients[session_id] = client
                logger.info(f"AST转写会话已启动: {session_id}")
            else:
                emit('ast_error', {'error': '连接服务器失败'})
                
        except Exception as e:
            logger.error(f"启动转写失败: {str(e)}")
            emit('ast_error', {'error': f'启动转写失败: {str(e)}'})
    
    @socketio.on('send_ast_audio_file')
    def handle_audio_file(data):
        """
        处理音频文件转写
        """
        try:
            session_id = data.get('session_id')
            audio_data = data.get('audio_data')  # base64编码的音频数据
            hot_words = data.get('hot_words')
            
            if not session_id or session_id not in active_ast_clients:
                emit('ast_error', {'error': '无效的会话ID'})
                return
            
            if not audio_data:
                emit('ast_error', {'error': '缺少音频数据'})
                return
            
            # 解码音频数据
            try:
                audio_bytes = base64.b64decode(audio_data)
            except Exception as e:
                emit('ast_error', {'error': f'音频数据解码失败: {str(e)}'})
                return
            
            # 发送音频进行转写
            client = active_ast_clients[session_id]
            client.send_audio_file(audio_bytes, hot_words)
            
        except Exception as e:
            logger.error(f"处理音频文件失败: {str(e)}")
            emit('ast_error', {'error': f'处理音频文件失败: {str(e)}'})
    
    @socketio.on('send_ast_realtime_audio')
    def handle_realtime_audio(data):
        """
        处理实时录音音频
        """
        try:
            session_id = data.get('session_id')
            audio_chunk = data.get('audio_chunk')  # base64编码的音频块
            is_first = data.get('is_first', False)
            is_last = data.get('is_last', False)
            hot_words = data.get('hot_words')
            
            if not session_id or session_id not in active_ast_clients:
                emit('ast_error', {'error': '无效的会话ID'})
                return
            
            if not audio_chunk:
                emit('ast_error', {'error': '缺少音频数据'})
                return
            
            # 解码音频数据
            try:
                audio_bytes = base64.b64decode(audio_chunk)
            except Exception as e:
                emit('ast_error', {'error': f'音频数据解码失败: {str(e)}'})
                return
            
            # 发送实时音频
            client = active_ast_clients[session_id]
            client.send_realtime_audio(audio_bytes, is_first, is_last, hot_words)
            
        except Exception as e:
            logger.error(f"处理实时音频失败: {str(e)}")
            emit('ast_error', {'error': f'处理实时音频失败: {str(e)}'})
    
    @socketio.on('stop_ast_transcription')
    def handle_stop_transcription(data):
        """
        停止转写
        """
        try:
            session_id = data.get('session_id')
            
            if session_id and session_id in active_ast_clients:
                client = active_ast_clients[session_id]
                client.close()
                del active_ast_clients[session_id]
                logger.info(f"AST转写会话已停止: {session_id}")
                
        except Exception as e:
            logger.error(f"停止转写失败: {str(e)}")
    
    @socketio.on('disconnect')
    def handle_disconnect():
        """
        处理客户端断开连接
        """
        # 清理所有相关的客户端连接
        sessions_to_remove = []
        for session_id, client in active_ast_clients.items():
            try:
                client.close()
                sessions_to_remove.append(session_id)
            except Exception as e:
                logger.error(f"清理会话失败: {str(e)}")
        
        for session_id in sessions_to_remove:
            if session_id in active_ast_clients:
                del active_ast_clients[session_id]


# 路由定义
@realtime_ast_bp.route('/realtime-ast')
def realtime_ast():
    """
    实时转写页面
    """
    return render_template('private/realtime_ast.html')


@realtime_ast_bp.route('/api/realtime-ast/test-connection', methods=['POST'])
def test_connection():
    """
    测试服务器连接
    """
    try:
        data = request.get_json()
        server_ip = data.get('server_ip', '127.0.0.1')
        server_port = data.get('server_port', '9992')
        
        # 简单的连接测试
        import socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(5)
        result = sock.connect_ex((server_ip, int(server_port)))
        sock.close()
        
        if result == 0:
            return jsonify({
                'success': True,
                'message': '连接成功',
                'server_url': f"ws://{server_ip}:{server_port}/tuling/ast/v3"
            })
        else:
            return jsonify({
                'success': False,
                'message': '连接失败，请检查服务器地址和端口'
            }), 400
            
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'连接测试失败: {str(e)}'
        }), 500