#!/usr/bin/env python3
"""
多语种转写配置测试脚本
用于测试和验证多语种转写服务的连接配置
"""

import requests
import websocket
import json
import time
from config import get_service_url, transcription_config

def test_websocket_connection(url, timeout=5):
    """
    测试WebSocket连接
    
    Args:
        url: WebSocket URL
        timeout: 超时时间（秒）
    
    Returns:
        tuple: (是否成功, 错误信息)
    """
    try:
        print(f"正在测试WebSocket连接: {url}")
        
        def on_open(ws):
            print("✅ WebSocket连接成功建立")
            ws.close()
        
        def on_error(ws, error):
            print(f"❌ WebSocket连接错误: {error}")
        
        def on_close(ws, close_status_code, close_msg):
            print(f"🔌 WebSocket连接已关闭: {close_status_code} {close_msg}")
        
        # 创建WebSocket连接
        ws = websocket.WebSocketApp(
            url,
            on_open=on_open,
            on_error=on_error,
            on_close=on_close
        )
        
        # 设置超时并运行
        ws.run_forever(ping_timeout=timeout)
        return True, None
        
    except Exception as e:
        error_msg = f"WebSocket连接失败: {str(e)}"
        print(f"❌ {error_msg}")
        return False, error_msg

def test_config_api():
    """测试配置API"""
    try:
        print("\n=== 测试配置API ===")
        
        # 测试获取配置
        print("正在获取当前配置...")
        response = requests.get('http://localhost:8000/kfpt/api/multilingual-realtime/config')
        
        if response.status_code == 200:
            config = response.json()
            print("✅ 配置API正常工作")
            print(f"当前配置: {json.dumps(config, indent=2, ensure_ascii=False)}")
            return True, config
        else:
            print(f"❌ 配置API错误: {response.status_code} {response.text}")
            return False, None
            
    except Exception as e:
        print(f"❌ 配置API测试失败: {str(e)}")
        return False, None

def suggest_alternative_config():
    """建议替代配置"""
    print("\n=== 建议的替代配置 ===")
    
    # 建议使用本地测试服务器或其他可用的服务
    suggestions = [
        {
            "name": "本地测试服务器",
            "host": "localhost",
            "port": 6666,
            "path": "/test",
            "protocol": "ws",
            "description": "使用本地WebSocket测试服务器"
        },
        {
            "name": "讯飞公有云服务",
            "host": "ws-api.xfyun.cn",
            "port": 443,
            "path": "/v2/iat",
            "protocol": "wss",
            "description": "使用讯飞公有云语音识别服务（需要API密钥）"
        }
    ]
    
    for i, suggestion in enumerate(suggestions, 1):
        print(f"\n{i}. {suggestion['name']}")
        print(f"   描述: {suggestion['description']}")
        print(f"   配置: {suggestion['protocol']}://{suggestion['host']}:{suggestion['port']}{suggestion['path']}")

def main():
    """主函数"""
    print("🔍 多语种转写配置测试")
    print("=" * 50)
    
    # 1. 获取当前配置
    print("\n=== 当前配置信息 ===")
    current_url = get_service_url('multilingual_transcription')
    config = transcription_config.MULTILINGUAL
    
    print(f"服务URL: {current_url}")
    print(f"主机: {config.host}")
    print(f"端口: {config.port}")
    print(f"路径: {config.path}")
    print(f"协议: {config.protocol}")
    
    # 2. 测试WebSocket连接
    print(f"\n=== 测试WebSocket连接 ===")
    success, error = test_websocket_connection(current_url)
    
    if not success:
        print(f"\n⚠️  当前配置的服务无法连接")
        print(f"错误信息: {error}")
        
        # 3. 测试配置API
        api_success, current_config = test_config_api()
        
        if api_success:
            print("\n✅ 配置API工作正常，您可以通过以下方式修改配置：")
            print("1. 在浏览器中打开: http://localhost:8000/kfpt/multilingual")
            print("2. 点击页面右上角的配置按钮（齿轮图标）")
            print("3. 在配置模态框中修改服务器地址和端口")
            print("4. 保存配置并测试连接")
        
        # 4. 建议替代配置
        suggest_alternative_config()
        
        print(f"\n💡 解决方案:")
        print("1. 检查私有化服务是否正在运行")
        print("2. 确认网络连接和防火墙设置")
        print("3. 使用配置页面修改为可用的服务地址")
        print("4. 联系系统管理员确认服务状态")
        
    else:
        print("\n✅ 多语种转写服务连接正常！")

if __name__ == "__main__":
    main()