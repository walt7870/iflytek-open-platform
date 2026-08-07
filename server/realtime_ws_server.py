# -*- coding: utf-8 -*-

"""
实时转写WebSocket服务器
处理前端WebSocket连接和API的交互
"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import ssl
import time
from datetime import datetime
from time import mktime
from urllib.parse import urlencode, quote
from wsgiref.handlers import format_date_time

import websockets
from dotenv import load_dotenv
from config import get_service_url, get_api_credentials, server_config

# 加载环境变量
load_dotenv()


class XunfeiWebSocketClient:
    """WebSocket客户端"""
    
    def __init__(self, appid, api_key, callback=None):
        self.appid = appid
        self.api_key = api_key
        self.callback = callback
        self.ws = None
        self.end_tag = '{"end": true}'
        
    def create_url(self):
        """创建WebSocket URL"""
        base_url = get_service_url('realtime')
        ts = str(int(time.time()))
        tt = (self.appid + ts).encode('utf-8')
        md5 = hashlib.md5()
        md5.update(tt)
        baseString = md5.hexdigest()
        baseString = bytes(baseString, encoding='utf-8')

        apiKey = self.api_key.encode('utf-8')
        signa = hmac.new(apiKey, baseString, hashlib.sha1).digest()
        signa = base64.b64encode(signa)
        signa = str(signa, 'utf-8')
        return base_url + "?appid=" + self.appid + "&ts=" + ts + "&signa=" + quote(signa)
    
    async def connect(self):
        """连接到WebSocket"""
        try:
            url = self.create_url()
            self.ws = await websockets.connect(url)
            print("已连接到WebSocket")
            return True
        except Exception as e:
            print(f"连接WebSocket失败: {e}")
            return False
    
    async def send_audio(self, audio_data, is_last=False):
        """发送音频数据"""
        if not self.ws:
            return False
        
        try:
            if is_last:
                await self.ws.send(self.end_tag)
            else:
                await self.ws.send(audio_data)
            return True
        except Exception as e:
            print(f"发送音频数据失败: {e}")
            return False
    
    async def listen_for_results(self):
        """监听返回的结果"""
        try:
            async for message in self.ws:
                result_dict = json.loads(message)
                if result_dict["action"] == "error":
                    error_msg = result_dict.get("desc", "未知错误")
                    print(f"API错误: {error_msg}")
                    if self.callback:
                        await self.callback({
                            'type': 'error',
                            'message': error_msg
                        })
                    continue
                if result_dict["action"] == "result":
                    data = json.loads(result_dict["data"])
                    rt = data["cn"]["st"]["rt"]
                    text = ''
                    for item in rt:
                        for ws in item["ws"]:
                            text += ws["cw"][0]["w"]
                    if self.callback:
                        await self.callback({
                            'type': 'result',
                            'text': text,
                            'is_final': data["cn"]["st"]["type"] == "0"
                        })
        except websockets.exceptions.ConnectionClosed:
            print("WebSocket连接已关闭")
        except Exception as e:
            print(f"监听结果时出错: {e}")
    
    async def close(self):
        """关闭连接"""
        if self.ws:
            await self.ws.close()


class RealtimeTranscriptionServer:
    """实时转写WebSocket服务器"""
    
    def __init__(self, host=None, port=None):
        self.host = host or server_config.LOCAL_WS.host
        self.port = port or server_config.LOCAL_WS.port
        self.clients = set()
        
        # 获取API凭证
        credentials = get_api_credentials('rtasr')
        self.appid = credentials.get('appid') or os.getenv('TTS_APPID')
        self.api_key = credentials.get('api_key') or os.getenv('TTS_KEY')
        
        if not all([self.appid, self.api_key]):
            raise ValueError("请在.env文件中配置API凭证")
    
    async def register_client(self, websocket):
        """注册客户端"""
        self.clients.add(websocket)
        print(f"客户端已连接，当前连接数: {len(self.clients)}")
    
    async def unregister_client(self, websocket):
        """注销客户端"""
        self.clients.discard(websocket)
        print(f"客户端已断开，当前连接数: {len(self.clients)}")
    
    async def handle_client(self, websocket):
        """处理客户端连接"""
        await self.register_client(websocket)
        
        # 为每个客户端创建WebSocket连接
        xunfei_client = None
        
        try:
            async def xunfei_callback(result):
                """结果回调"""
                try:
                    await websocket.send(json.dumps(result))
                except websockets.exceptions.ConnectionClosed:
                    pass
            
            xunfei_client = XunfeiWebSocketClient(
                self.appid, 
                self.api_key,
                callback=xunfei_callback
            )
            
            # 连接到
            if not await xunfei_client.connect():
                await websocket.send(json.dumps({
                    'type': 'error',
                    'message': '连接API失败'
                }))
                return
            
            # 开始监听结果
            listen_task = asyncio.create_task(xunfei_client.listen_for_results())
            
            # 处理客户端消息
            async for message in websocket:
                try:
                    data = json.loads(message)
                    
                    if data.get('type') == 'audio':
                        # 处理音频数据
                        audio_data = base64.b64decode(data.get('data', ''))
                        is_last = data.get('is_last', False)
                        
                        await xunfei_client.send_audio(audio_data, is_last)
                        
                        if is_last:
                            # 如果是最后一帧，等待一段时间后关闭连接
                            await asyncio.sleep(2)
                            break
                    
                except json.JSONDecodeError:
                    await websocket.send(json.dumps({
                        'type': 'error',
                        'message': '无效的JSON格式'
                    }))
                except Exception as e:
                    await websocket.send(json.dumps({
                        'type': 'error',
                        'message': f'处理消息时出错: {str(e)}'
                    }))
            
            # 取消监听任务
            listen_task.cancel()
            
        except websockets.exceptions.ConnectionClosed:
            print("客户端连接已关闭")
        except Exception as e:
            print(f"处理客户端时出错: {e}")
        finally:
            if xunfei_client:
                await xunfei_client.close()
            await self.unregister_client(websocket)
    
    async def start_server(self):
        """启动WebSocket服务器"""
        print(f"启动实时转写WebSocket服务器: ws://{self.host}:{self.port}")
        
        server = await websockets.serve(
            self.handle_client,
            self.host,
            self.port
        )
        
        print("实时转写WebSocket服务器已启动")
        await server.wait_closed()


if __name__ == "__main__":
    server = RealtimeTranscriptionServer()
    asyncio.run(server.start_server())