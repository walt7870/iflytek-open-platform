#!/usr/bin/env python3
"""
配置测试脚本
验证所有服务的配置是否正确
"""

import sys
import os

# 添加当前目录到Python路径
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from config import get_service_url, get_api_credentials, server_config, api_config

def test_service_urls():
    """测试服务URL配置"""
    print("=== 服务URL配置测试 ===")
    
    services = [
        ('realtime', '实时转写'),
        ('multilingual_transcription', '多语种转写'),
        ('iat', '语音识别'),
        ('dialect', '方言识别'),
        ('tts', '语音合成'),
        ('language_detection', '语言检测'),
        ('local_ws', '本地WebSocket服务器')
    ]
    
    for service_key, service_name in services:
        url = get_service_url(service_key)
        status = "✅" if url else "❌"
        print(f"{status} {service_name}: {url}")
    
    print()

def test_api_credentials():
    """测试API凭证配置"""
    print("=== API凭证配置测试 ===")
    
    credentials_services = [
        ('transcribe', '方言识别'),
        ('rtasr', '实时转写'),
        ('tts', '语音合成')
    ]
    
    for service_key, service_name in credentials_services:
        creds = get_api_credentials(service_key)
        has_creds = bool(creds and any(creds.values()))
        status = "✅" if has_creds else "❌"
        print(f"{status} {service_name}: {len(creds)} 个凭证字段")
        if has_creds:
            for key, value in creds.items():
                masked_value = value[:8] + "..." if value and len(value) > 8 else value
                print(f"    {key}: {masked_value}")
    
    print()

def test_server_config():
    """测试服务器配置"""
    print("=== 服务器配置测试 ===")
    
    print(f"✅ Flask Host: {server_config.FLASK_HOST}")
    print(f"✅ Flask Port: {server_config.FLASK_PORT}")
    print(f"✅ Local WebSocket: {server_config.LOCAL_WS.url}")
    
    print()

def test_environment_variables():
    """测试环境变量加载"""
    print("=== 环境变量测试 ===")
    
    env_vars = [
        'TTS_APPID',
        'TTS_KEY', 
        'TTS_SECRET',
        'RTASR_APPID',
        'RTASR_API_KEY',
        'TRANSCRIBE_APPID',
        'TRANSCRIBE_KEY'
    ]
    
    for var in env_vars:
        value = os.getenv(var)
        status = "✅" if value else "❌"
        masked_value = value[:8] + "..." if value and len(value) > 8 else value
        print(f"{status} {var}: {masked_value}")
    
    print()

def main():
    """主测试函数"""
    print("🔧 语音服务配置统一化测试")
    print("=" * 50)
    
    try:
        test_service_urls()
        test_api_credentials()
        test_server_config()
        test_environment_variables()
        
        print("🎉 配置测试完成！")
        print("📝 说明：")
        print("   ✅ = 配置正确")
        print("   ❌ = 配置缺失或错误")
        print()
        print("🚀 现在可以启动应用：python3 app.py")
        
    except Exception as e:
        print(f"❌ 配置测试失败: {e}")
        import traceback
        traceback.print_exc()
        return 1
    
    return 0

if __name__ == "__main__":
    sys.exit(main())