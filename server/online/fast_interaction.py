#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
极速交互服务模块
支持A-A、V-A、A-V、V-V四种交互模式的WebSocket服务
基于讯飞星火大模型的实时音视频交互
"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import tempfile
import time
import uuid
from datetime import datetime
from urllib.parse import urlencode, urlparse

import websockets
from config import get_api_credentials
from flask import Blueprint, jsonify, request
from flask_socketio import emit

# 创建蓝图
fast_interaction_bp = Blueprint('fast_interaction', __name__)

# 配置常量（优先配置文件/环境变量）
SPARK_CREDS = get_api_credentials('spark') or {}
APP_ID = SPARK_CREDS.get('app_id') or os.getenv('XUNFEI_APP_ID', '')
API_SECRET = SPARK_CREDS.get('api_secret') or os.getenv('XUNFEI_API_SECRET', '')
API_KEY = SPARK_CREDS.get('api_key') or os.getenv('XUNFEI_API_KEY', '')

# 星火大模型WebSocket地址（与参考实现保持一致）
SPARK_URL = "wss://sparkos.xfyun.cn/v1/openapi/chat"

class FastInteractionHandler:
    """极速交互处理器"""
    
    def __init__(self, app_id=None, api_key=None, api_secret=None):
        self.app_id = app_id or APP_ID
        self.api_key = api_key or API_KEY
        self.api_secret = api_secret or API_SECRET
        self.websocket = None
        self.session_id = str(uuid.uuid4())
        
    def generate_auth_url(self):
        """生成鉴权URL"""
        # RFC1123格式的时间戳
        date = datetime.utcnow().strftime('%a, %d %b %Y %H:%M:%S GMT')
        
        # 解析URL
        parsed_url = urlparse(SPARK_URL)
        host = parsed_url.netloc
        path = parsed_url.path
        
        # 生成签名字符串
        signature_origin = f"host: {host}\ndate: {date}\nGET {path} HTTP/1.1"
        
        # 计算签名
        signature_sha = hmac.new(
            self.api_secret.encode('utf-8'),
            signature_origin.encode('utf-8'),
            digestmod=hashlib.sha256
        ).digest()
        signature_sha_base64 = base64.b64encode(signature_sha).decode()
        
        # 构建authorization字符串
        authorization_origin = f'api_key="{self.api_key}", algorithm="hmac-sha256", headers="host date request-line", signature="{signature_sha_base64}"'
        authorization = base64.b64encode(authorization_origin.encode('utf-8')).decode()
        
        # 构建请求参数
        params = {
            'authorization': authorization,
            'date': date,
            'host': host
        }
        
        return f"{SPARK_URL}?{urlencode(params)}"
    
    async def connect(self):
        """建立WebSocket连接"""
        try:
            auth_url = self.generate_auth_url()
            self.websocket = await websockets.connect(auth_url)
            return True
        except Exception as e:
            print(f"连接失败: {e}")
            return False
    
    async def disconnect(self):
        """断开WebSocket连接"""
        if self.websocket:
            await self.websocket.close()
            self.websocket = None
    
    def create_stream_message(self, content_b64: str, status: int) -> str:
        """按参考实现创建带音频分片的请求数据。"""
        data = {
            "header": {
                "app_id": self.app_id,
                "uid": self.session_id,
                "status": status,
                "stmid": "1",
                "scene": "main_box",
                "msc.lat": 19.65309164062,
                "msc.lng": 109.259056086,
                "ver_type": "web_demo",
                "os_sys": "web",
                "interact_mode": "oneshot"
            },
            "parameter": {
                "iat": {
                    "iat": {
                        "encoding": "utf8",
                        "compress": "raw",
                        "format": "json"
                    }
                },
                "nlp": {
                    "nlp": {
                        "encoding": "utf8",
                        "compress": "raw",
                        "format": "json"
                    },
                    "new_session": "global"
                },
                "tts": {
                    "vcn": "x5_lingfeiyi_flow",
                    "speed": 50,
                    "volume": 50,
                    "pitch": 50,
                    "tts": {
                        "encoding": "raw",
                        "sample_rate": 16000,
                        "channels": 1,
                        "bit_depth": 16,
                        "frame_size": 0
                    }
                }
            },
            "payload": {
                "audio": {
                    "status": status,
                    "audio": content_b64,
                    "encoding": "raw",
                    "sample_rate": 16000,
                    "channels": 1,
                    "bit_depth": 16,
                    "frame_size": 0
                }
            }
        }
        return json.dumps(data)
    
    async def stream_audio_bytes(self, audio_bytes: bytes) -> dict | None:
        """将音频按1280字节分片发送，并接收直到TTS完成或连接关闭。"""
        if not self.websocket:
            return None
        try:
            print(f"[FastInteraction] 开始流式发送，字节长度={len(audio_bytes)}")
            offset = 0
            chunk_size = 1280
            count = 0
            last_response = None
            collected_tts = bytearray()
            while True:
                chunk = audio_bytes[offset:offset + chunk_size]
                if not chunk:
                    break
                if count == 0:
                    status = 0
                elif len(chunk) == chunk_size:
                    status = 1
                else:
                    status = 2
                count += 1
                offset += len(chunk)
                content_b64 = base64.b64encode(chunk).decode()
                message = self.create_stream_message(content_b64, status)
                await self.websocket.send(message)
                # 40ms节流，模拟实时发送
                await asyncio.sleep(0.04)
                # 尝试读取可用响应
                try:
                    recv = await asyncio.wait_for(self.websocket.recv(), timeout=0.01)
                    data = json.loads(recv)
                    last_response = data
                    # 收集TTS音频
                    tts_payload = data.get("payload", {}).get("tts", {})
                    if tts_payload and tts_payload.get("audio"):
                        try:
                            collected_tts.extend(base64.b64decode(tts_payload["audio"]))
                        except Exception:
                            pass
                    # 当TTS状态为2，认为完成
                    if data.get("payload", {}).get("tts", {}).get("status") == 2:
                        break
                except asyncio.TimeoutError:
                    pass
            # 发送完成后，继续 drain 剩余的响应，直到拿到最终TTS结束或超时
            try:
                while True:
                    recv = await asyncio.wait_for(self.websocket.recv(), timeout=1.0)
                    data = json.loads(recv)
                    last_response = data
                    tts_payload = data.get("payload", {}).get("tts", {})
                    if tts_payload and tts_payload.get("audio"):
                        try:
                            collected_tts.extend(base64.b64decode(tts_payload["audio"]))
                        except Exception:
                            pass
                    if data.get("payload", {}).get("tts", {}).get("status") == 2:
                        break
            except asyncio.TimeoutError:
                pass
            print(f"[FastInteraction] 流式发送结束，发送块数={count}，收集音频字节={len(collected_tts)}")
            result = {
                'upstream': last_response
            }
            if len(collected_tts) > 0:
                result['audio_base64'] = base64.b64encode(bytes(collected_tts)).decode()
                # 可选：落盘便于排查
                try:
                    path = os.path.join(tempfile.gettempdir(), f"fast_interaction_{int(time.time())}.pcm")
                    with open(path, 'wb') as f:
                        f.write(collected_tts)
                    print(f"[FastInteraction] 已写入PCM音频: {path}")
                except Exception as e:
                    print(f"[FastInteraction] 写入PCM失败: {e}")
            return result
        except Exception as e:
            print(f"流式发送失败: {e}")
            return None
    
    async def receive_data(self):
        """接收服务器数据"""
        if not self.websocket:
            return None
            
        try:
            response = await self.websocket.recv()
            data = json.loads(response)
            return data
        except Exception as e:
            print(f"接收数据失败: {e}")
            return None
    
    def process_audio_file(self, file_path):
        """处理音频文件"""
        try:
            with open(file_path, 'rb') as f:
                audio_data = f.read()
            return base64.b64encode(audio_data).decode()
        except Exception as e:
            print(f"处理音频文件失败: {e}")
            return None
    
    def process_video_file(self, file_path):
        """处理视频文件"""
        try:
            with open(file_path, 'rb') as f:
                video_data = f.read()
            return base64.b64encode(video_data).decode()
        except Exception as e:
            print(f"处理视频文件失败: {e}")
            return None
    
    def save_audio_result(self, audio_data, output_path=None):
        """保存音频结果"""
        try:
            if output_path is None:
                output_path = os.path.join(tempfile.gettempdir(), f"result_{int(time.time())}.wav")
            
            audio_bytes = base64.b64decode(audio_data)
            with open(output_path, 'wb') as f:
                f.write(audio_bytes)
            return output_path
        except Exception as e:
            print(f"保存音频结果失败: {e}")
            return None
    
    def save_video_result(self, video_data, output_path=None):
        """保存视频结果"""
        try:
            if output_path is None:
                output_path = os.path.join(tempfile.gettempdir(), f"result_{int(time.time())}.mp4")
            
            video_bytes = base64.b64decode(video_data)
            with open(output_path, 'wb') as f:
                f.write(video_bytes)
            return output_path
        except Exception as e:
            print(f"保存视频结果失败: {e}")
            return None

# 全局处理器实例
handler = FastInteractionHandler()

@fast_interaction_bp.route('/api/fast-interaction/connect', methods=['POST'])
def connect_service():
    """连接极速交互服务（兼容旧接口，但不再依赖子页面传参）"""
    try:
        # 直接使用服务器集中配置的凭证
        app_id = APP_ID
        api_key = API_KEY
        api_secret = API_SECRET
        if not (app_id and api_key and api_secret):
            return jsonify({
                'success': False,
                'message': '服务端未配置SPARK凭证，请在环境变量或配置中设置'
            }), 500
        global handler
        handler = FastInteractionHandler(app_id, api_key, api_secret)
        return jsonify({
            'success': True,
            'message': '使用服务端配置初始化连接参数完成',
            'session_id': handler.session_id
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'连接失败: {str(e)}'
        }), 500

@fast_interaction_bp.route('/api/fast-interaction/process', methods=['POST'])
def process_interaction():
    """处理交互请求"""
    try:
        data = request.get_json()
        mode = data.get('mode', 'A-A')
        content = data.get('content', '')
        content_type = data.get('content_type', 'audio')
        
        if not content:
            return jsonify({
                'success': False,
                'message': '缺少内容: content 不能为空'
            }), 400
        if content_type != 'audio':
            return jsonify({
                'success': False,
                'message': '当前仅支持音频输入（audio）'
            }), 400
        
        # 将前端传来的 base64 内容还原为原始字节，按1280分片流式发送
        try:
            audio_bytes = base64.b64decode(content)
        except Exception:
            return jsonify({
                'success': False,
                'message': 'content 不是有效的base64'
            }), 400
        
        # 同步执行：连接-流式发送-接收
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        
        # 确保已有凭证（来自 /connect 或环境变量）
        connected = loop.run_until_complete(handler.connect())
        if not connected:
            return jsonify({
                'success': False,
                'message': '上游服务连接失败'
            }), 502
        
        try:
            response = loop.run_until_complete(handler.stream_audio_bytes(audio_bytes))
            if response is None:
                return jsonify({
                    'success': False,
                    'message': '未收到上游响应或TTS未完成'
                }), 504
            
            return jsonify({
                'success': True,
                'message': '处理完成',
                'data': response
            })
        finally:
            # 主动断开，避免连接泄漏
            try:
                loop.run_until_complete(handler.disconnect())
            except Exception:
                pass
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'处理失败: {str(e)}'
        }), 500

def init_socketio_events(socketio):
    """初始化SocketIO事件"""
    
    @socketio.on('fast_interaction_connect')
    def handle_connect(data):
        """处理连接事件"""
        try:
            # 异步连接到服务器
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            
            success = loop.run_until_complete(handler.connect())
            
            if success:
                emit('fast_interaction_connected', {
                    'success': True,
                    'message': '连接成功',
                    'session_id': handler.session_id
                })
            else:
                emit('fast_interaction_error', {
                    'success': False,
                    'message': '连接失败'
                })
        except Exception as e:
            emit('fast_interaction_error', {
                'success': False,
                'message': f'连接异常: {str(e)}'
            })
    
    @socketio.on('fast_interaction_send')
    def handle_send(data):
        """处理发送数据事件"""
        try:
            mode = data.get('mode', 'A-A')
            content = data.get('content', '')
            content_type = data.get('content_type', 'audio')
            
            # 异步发送和接收数据
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            
            # 发送数据
            send_success = loop.run_until_complete(
                handler.send_data(mode, content, content_type)
            )
            
            if send_success:
                # 接收响应
                response = loop.run_until_complete(handler.receive_data())
                
                if response:
                    emit('fast_interaction_response', {
                        'success': True,
                        'data': response
                    })
                else:
                    emit('fast_interaction_error', {
                        'success': False,
                        'message': '接收响应失败'
                    })
            else:
                emit('fast_interaction_error', {
                    'success': False,
                    'message': '发送数据失败'
                })
        except Exception as e:
            emit('fast_interaction_error', {
                'success': False,
                'message': f'处理异常: {str(e)}'
            })
    
    @socketio.on('fast_interaction_disconnect')
    def handle_disconnect():
        """处理断开连接事件"""
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            
            loop.run_until_complete(handler.disconnect())
            
            emit('fast_interaction_disconnected', {
                'success': True,
                'message': '已断开连接'
            })
        except Exception as e:
            emit('fast_interaction_error', {
                'success': False,
                'message': f'断开连接异常: {str(e)}'
            })