"""
配置管理模块
统一管理各个服务的连接配置
"""
import os

from dotenv import load_dotenv

# 加载环境变量
load_dotenv()


class ServiceConfig:
    """服务配置基类"""
    
    def __init__(self, service_name):
        self.service_name = service_name
        self.host = os.getenv(f'{service_name}_HOST')
        self.port = int(os.getenv(f'{service_name}_PORT', 80))
        self.path = os.getenv(f'{service_name}_PATH', '/')
        self.protocol = os.getenv(f'{service_name}_PROTOCOL', 'ws')
    
    @property
    def url(self):
        """构建完整的WebSocket URL"""
        return f"{self.protocol}://{self.host}:{self.port}{self.path}"
    
    @property
    def base_url(self):
        """构建基础URL（不包含路径）"""
        return f"{self.protocol}://{self.host}:{self.port}"


class TranscriptionConfig:
    """转写服务配置"""
    
    # 实时转写配置
    REALTIME = ServiceConfig('REALTIME_TRANSCRIPTION')
    
    # 多语种转写配置
    MULTILINGUAL = ServiceConfig('MULTILINGUAL_TRANSCRIPTION')
    
    # 语音识别配置 (IAT)
    IAT = ServiceConfig('IAT_TRANSCRIPTION')
    
    # 方言识别配置
    DIALECT = ServiceConfig('DIALECT_TRANSCRIPTION')
    
    # 语言检测配置
    LANGUAGE_DETECTION = ServiceConfig('LANGUAGE_DETECTION')


class SynthesisConfig:
    """语音合成服务配置"""
    
    TTS = ServiceConfig('TTS')


class ServerConfig:
    """服务器配置"""

    # 本地WebSocket服务器配置
    LOCAL_WS = ServiceConfig('LOCAL_WS_SERVER')

    # Flask应用配置
    FLASK_HOST = os.getenv('FLASK_HOST', '0.0.0.0')
    FLASK_PORT = int(os.getenv('FLASK_PORT', 8001))


class UIConfig:
    """UI 界面配置"""

    # 是否显示全局 API 配置区域（默认不显示）
    SHOW_GLOBAL_API_CONFIG = os.getenv('SHOW_GLOBAL_API_CONFIG', 'false').lower() in ('true', '1', 'yes')


class APIConfig:
    """API凭证配置"""
    
    # 方言识别API凭证
    TRANSCRIBE_APPID = os.getenv('TRANSCRIBE_APPID')
    TRANSCRIBE_KEY = os.getenv('TRANSCRIBE_KEY')
    TRANSCRIBE_SECRET_KEY = os.getenv('TRANSCRIBE_SECRET_KEY')
    
    # 实时转写API凭证 (RTASR)
    RTASR_APPID = os.getenv('RTASR_APPID')
    RTASR_API_KEY = os.getenv('RTASR_API_KEY')
    
    # 语音合成API凭证
    TTS_APPID = os.getenv('TTS_APPID')
    TTS_KEY = os.getenv('TTS_KEY')
    TTS_SECRET = os.getenv('TTS_SECRET')

    # Spark 极速交互凭证（新增）
    SPARK_APP_ID = os.getenv('SPARK_APP_ID')
    SPARK_API_KEY = os.getenv('SPARK_API_KEY')
    SPARK_API_SECRET = os.getenv('SPARK_API_SECRET')


# 便捷访问实例
transcription_config = TranscriptionConfig()
synthesis_config = SynthesisConfig()
server_config = ServerConfig()
api_config = APIConfig()
ui_config = UIConfig()


def get_service_url(service_type):
    """
    根据服务类型获取对应的WebSocket URL
    
    Args:
        service_type: 服务类型，可选值：
            - 'realtime': 实时转写
            - 'multilingual': 多语种转写
            - 'iat': 语音识别
            - 'dialect': 方言识别
            - 'tts': 语音合成
            - 'language_detection': 语言检测
            - 'local_ws': 本地WebSocket服务器
    
    Returns:
        str: WebSocket URL
    """
    service_map = {
        'realtime': transcription_config.REALTIME.url,
        'multilingual_transcription': transcription_config.MULTILINGUAL.url,
        'iat': transcription_config.IAT.url,
        'dialect': transcription_config.DIALECT.url,
        'language_detection': transcription_config.LANGUAGE_DETECTION.url,
        'tts': synthesis_config.TTS.url,
        'local_ws': server_config.LOCAL_WS.url,
    }
    
    return service_map.get(service_type)


def get_api_credentials(service_type):
    """
    根据服务类型获取API凭证
    
    Args:
        service_type: 服务类型，可选值：
            - 'transcribe': 方言识别
            - 'rtasr': 实时转写
            - 'tts': 语音合成
    
    Returns:
        dict: API凭证字典
    """
    if service_type == 'transcribe':
        return {
            'appid': api_config.TRANSCRIBE_APPID,
            'key': api_config.TRANSCRIBE_KEY,
            'secret_key': api_config.TRANSCRIBE_SECRET_KEY
        }
    elif service_type == 'rtasr':
        return {
            'appid': api_config.RTASR_APPID,
            'api_key': api_config.RTASR_API_KEY
        }
    elif service_type == 'tts':
        return {
            'appid': api_config.TTS_APPID,
            'key': api_config.TTS_KEY,
            'secret': api_config.TTS_SECRET
        }
    elif service_type == 'spark':
        return {
            'app_id': api_config.SPARK_APP_ID,
            'api_key': api_config.SPARK_API_KEY,
            'api_secret': api_config.SPARK_API_SECRET
        }
    else:
        return {}


if __name__ == "__main__":
    # 测试配置
    print("=== 服务配置测试 ===")
    print(f"实时转写URL: {get_service_url('realtime')}")
    print(f"多语种转写URL: {get_service_url('multilingual')}")
    print(f"语音识别URL: {get_service_url('iat')}")
    print(f"方言识别URL: {get_service_url('dialect')}")
    print(f"语音合成URL: {get_service_url('tts')}")
    print(f"语言检测URL: {get_service_url('language_detection')}")
    print(f"本地WebSocket服务器URL: {get_service_url('local_ws')}")
    
    print("\n=== API凭证测试 ===")
    print(f"方言识别凭证: {get_api_credentials('transcribe')}")
    print(f"实时转写凭证: {get_api_credentials('rtasr')}")
    print(f"语音合成凭证: {get_api_credentials('tts')}")
    
    print(f"\n=== Flask服务器配置 ===")
    print(f"Host: {server_config.FLASK_HOST}")
    print(f"Port: {server_config.FLASK_PORT}")