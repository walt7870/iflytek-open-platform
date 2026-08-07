#!/usr/bin/env python3
"""
测试新配置的WebSocket连接
"""

import asyncio
import websockets
import json
import requests

async def test_websocket_with_new_config():
    """测试使用新配置的WebSocket连接"""
    
    # 1. 获取当前配置
    print("=== 获取当前配置 ===")
    try:
        response = requests.get('http://localhost:8000/kfpt/api/multilingual-realtime/config')
        if response.status_code == 200:
            config = response.json()
            print(f"✅ 当前配置: {json.dumps(config, indent=2, ensure_ascii=False)}")
            
            # 构建WebSocket URL
            ws_url = config['url']
            print(f"🔗 WebSocket URL: {ws_url}")
            
            # 2. 测试WebSocket连接
            print(f"\n=== 测试WebSocket连接 ===")
            try:
                async with websockets.connect(ws_url) as websocket:
                    print("✅ WebSocket连接成功建立")
                    
                    # 接收欢迎消息
                    welcome_msg = await websocket.recv()
                    welcome_data = json.loads(welcome_msg)
                    print(f"📨 收到欢迎消息: {welcome_data}")
                    
                    # 发送测试消息
                    test_message = {
                        "type": "start",
                        "language": "zh-CN",
                        "format": "pcm"
                    }
                    await websocket.send(json.dumps(test_message))
                    print(f"📤 发送测试消息: {test_message}")
                    
                    # 接收响应
                    response_msg = await websocket.recv()
                    response_data = json.loads(response_msg)
                    print(f"📨 收到响应: {response_data}")
                    
                    # 发送结束消息
                    end_message = {"type": "end"}
                    await websocket.send(json.dumps(end_message))
                    print(f"📤 发送结束消息: {end_message}")
                    
                    # 接收结束响应
                    end_response = await websocket.recv()
                    end_data = json.loads(end_response)
                    print(f"📨 收到结束响应: {end_data}")
                    
                    print("✅ WebSocket通信测试成功！")
                    
            except Exception as e:
                print(f"❌ WebSocket连接失败: {e}")
                return False
                
        else:
            print(f"❌ 获取配置失败: {response.status_code} {response.text}")
            return False
            
    except Exception as e:
        print(f"❌ 配置API测试失败: {e}")
        return False
    
    return True

async def main():
    """主函数"""
    print("🧪 测试新配置的WebSocket连接")
    print("=" * 50)
    
    success = await test_websocket_with_new_config()
    
    if success:
        print("\n🎉 所有测试通过！多语种转写服务配置正常工作。")
        print("\n💡 现在您可以：")
        print("1. 在浏览器中访问: http://localhost:8000/kfpt/multilingual")
        print("2. 点击配置按钮查看当前配置")
        print("3. 测试语音转写功能")
    else:
        print("\n❌ 测试失败，请检查配置和服务状态。")

if __name__ == "__main__":
    asyncio.run(main())