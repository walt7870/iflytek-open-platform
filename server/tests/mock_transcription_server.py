#!/usr/bin/env python3
"""
简单的WebSocket测试服务器
用于测试多语种转写功能
"""

import asyncio
import websockets
import json
import logging

# 设置日志
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class MockTranscriptionServer:
    """模拟转写服务器"""
    
    def __init__(self):
        self.clients = set()
    
    async def register_client(self, websocket):
        """注册客户端"""
        self.clients.add(websocket)
        logger.info(f"客户端已连接: {websocket.remote_address}")
    
    async def unregister_client(self, websocket):
        """注销客户端"""
        self.clients.discard(websocket)
        logger.info(f"客户端已断开: {websocket.remote_address}")
    
    async def handle_message(self, websocket, message):
        """处理客户端消息"""
        try:
            data = json.loads(message)
            logger.info(f"收到消息: {data}")
            
            # 模拟转写响应
            if data.get('type') == 'start':
                # 发送开始响应
                response = {
                    "type": "start",
                    "status": "success",
                    "message": "转写已开始"
                }
                await websocket.send(json.dumps(response, ensure_ascii=False))
                
            elif data.get('type') == 'audio':
                # 模拟音频处理和转写结果
                mock_result = {
                    "type": "result",
                    "data": {
                        "text": "这是模拟的转写结果",
                        "language": "zh-CN",
                        "confidence": 0.95,
                        "timestamp": data.get('timestamp', 0)
                    }
                }
                await websocket.send(json.dumps(mock_result, ensure_ascii=False))
                
            elif data.get('type') == 'end':
                # 发送结束响应
                response = {
                    "type": "end",
                    "status": "success",
                    "message": "转写已结束"
                }
                await websocket.send(json.dumps(response, ensure_ascii=False))
                
        except json.JSONDecodeError:
            error_response = {
                "type": "error",
                "message": "无效的JSON格式"
            }
            await websocket.send(json.dumps(error_response, ensure_ascii=False))
        except Exception as e:
            error_response = {
                "type": "error",
                "message": f"处理消息时出错: {str(e)}"
            }
            await websocket.send(json.dumps(error_response, ensure_ascii=False))
    
    async def handle_client(self, websocket):
        """处理客户端连接"""
        await self.register_client(websocket)
        try:
            # 发送欢迎消息
            welcome = {
                "type": "connected",
                "message": "欢迎连接到模拟转写服务器",
                "server": "Mock Transcription Server v1.0"
            }
            await websocket.send(json.dumps(welcome, ensure_ascii=False))
            
            # 处理消息
            async for message in websocket:
                await self.handle_message(websocket, message)
                
        except websockets.exceptions.ConnectionClosed:
            logger.info("客户端连接已关闭")
        except Exception as e:
            logger.error(f"处理客户端时出错: {e}")
        finally:
            await self.unregister_client(websocket)

async def main():
    """启动WebSocket服务器"""
    server = MockTranscriptionServer()
    
    # 启动服务器
    host = "localhost"
    port = 9991  # 使用不同的端口避免冲突
    
    logger.info(f"启动模拟转写服务器: ws://{host}:{port}")
    
    async with websockets.serve(server.handle_client, host, port):
        logger.info(f"✅ 服务器已启动，监听 ws://{host}:{port}")
        logger.info("按 Ctrl+C 停止服务器")
        
        # 保持服务器运行
        await asyncio.Future()  # 永远等待

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("服务器已停止")
    except Exception as e:
        logger.error(f"服务器启动失败: {e}")