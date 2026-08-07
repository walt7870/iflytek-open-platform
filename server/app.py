#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
语音服务平台主应用
整合多语种转写、多方言转写、多语种识别和语音合成功能
"""

# 在导入其他模块之前进行 monkey_patch，解决 gunicorn eventlet 模式下的 RLock 错误
try:
    import eventlet
    eventlet.monkey_patch()
except ImportError:
    pass

import argparse
import asyncio
import base64
import os
import sys
import threading
from urllib.parse import urlparse
from urllib.request import Request, urlopen

# 添加当前目录到 Python 路径，确保可以导入同目录下的模块
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

try:
    from config import server_config
except ImportError:
    # 如果上述导入失败，尝试相对导入（主要用于包模式）
    from .config import server_config

import engineio
import engineio.payload
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from flask_socketio import SocketIO

# Monkey patch Engine.IO Payload to allow more packets when clients fall back to polling.
# Realtime audio should use WebSocket, but this keeps polling fallback from crashing.
engineio.payload.Payload.max_decode_packets = 5000

# 公共模块导入
from language_detection import language_detection_bp
# 在线能力模块导入
from online.comprehensive_interaction import comprehensive_bp
from online.comprehensive_interaction import \
    init_socketio_events as init_comprehensive_socketio_events
from online.dialect_transcription import dialect_bp
from online.fast_interaction import fast_interaction_bp
from online.fast_interaction import \
    init_socketio_events as init_fast_interaction_socketio_events
from online.file_transcription import file_transcription_bp
from online.iat_transcription import init_socketio_events as init_iat_socketio_events
from online.iat_transcription import iat_bp
from online.realtime_transcription import \
    init_socketio_events as init_realtime_socketio_events
from online.realtime_transcription import realtime_bp
from online.rtasr_llm_transcription import \
    init_socketio_events as init_rtasr_llm_socketio_events
from online.rtasr_llm_transcription import rtasr_llm_bp
from online.speech_synthesis import \
    get_credentials as get_synthesis_credentials
from online.speech_synthesis import synthesis_bp
from online.super_smart_tts import super_smart_tts_bp
from online.voice_clone import voice_clone_bp
from online.voiceprint import voiceprint_bp
# 私有化引擎能力模块导入
from private.asrc_transcription import asrc_transcription_bp, init_asrc_service
from private.local_dialect_transcription import \
    init_socketio_events as init_local_dialect_realtime_socketio_events
from private.local_dialect_transcription import local_dialect_bp
from private.multilingual_transcription import \
    TRANSCRIPTION_LANGUAGES as LANGUAGES
from private.multilingual_transcription import \
    get_credentials as get_transcribe_credentials
from private.multilingual_transcription import \
    init_socketio_events as init_multilingual_realtime_socketio_events
from private.multilingual_transcription import multilingual_bp
from private.pri_iat_transcription import (init_pri_iat_socketio_events,
                                           pri_iat_bp)
from private.pri_tts import pri_tts_bp
from private.realtime_ast import init_ast_socketio_events, realtime_ast_bp
from private.speaker_enrollment import speaker_enrollment_bp
from realtime_ws_server import RealtimeTranscriptionServer
# 工具模块导入
from tools.compare_service import tools_bp

# 获取项目根目录路径
project_root = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.dirname(project_root)

# 加载环境变量
load_dotenv(os.path.join(parent_dir, '.env'))

# 创建Flask应用，指定模板和静态文件路径，添加kfpt上下文路径
app = Flask(__name__, 
           template_folder=os.path.join(parent_dir, 'templates'),
           static_folder=os.path.join(parent_dir, 'kfptss'),
           static_url_path='/kfpt')
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'your-secret-key-here')

# 创建SocketIO实例，添加kfpt路径前缀
# 在开发环境(直接运行app.py)使用threading模式以兼容asyncio WebSocket服务
# 在生产环境(gunicorn)使用自动检测(通常为eventlet)
async_mode = 'threading' if __name__ == '__main__' else None
socketio = SocketIO(
    app,
    cors_allowed_origins="*",
    async_mode=async_mode,
    path='/kfpt/socket.io',
    manage_session=False,
    max_http_buffer_size=100 * 1024 * 1024,
    max_decode_packets=5000,
    logger=False,
    engineio_logger=False,
    transports=['polling', 'websocket'],
    allow_upgrades=True,
)

init_realtime_socketio_events(socketio)
init_comprehensive_socketio_events(socketio)
init_iat_socketio_events(socketio)
init_rtasr_llm_socketio_events(socketio)
init_multilingual_realtime_socketio_events(socketio)
init_local_dialect_realtime_socketio_events(socketio)
init_fast_interaction_socketio_events(socketio)
init_asrc_service(socketio)
init_ast_socketio_events(socketio)
init_pri_iat_socketio_events(socketio)

# 注册蓝图，添加kfpt前缀
app.register_blueprint(multilingual_bp, url_prefix='/kfpt')
app.register_blueprint(comprehensive_bp, url_prefix='/kfpt')
app.register_blueprint(dialect_bp, url_prefix='/kfpt')
app.register_blueprint(synthesis_bp, url_prefix='/kfpt')
app.register_blueprint(super_smart_tts_bp, url_prefix='/kfpt')
app.register_blueprint(voice_clone_bp, url_prefix='/kfpt')
app.register_blueprint(voiceprint_bp, url_prefix='/kfpt')
app.register_blueprint(language_detection_bp, url_prefix='/kfpt')
app.register_blueprint(realtime_bp, url_prefix='/kfpt')
app.register_blueprint(iat_bp, url_prefix='/kfpt')
app.register_blueprint(rtasr_llm_bp, url_prefix='/kfpt')
app.register_blueprint(file_transcription_bp, url_prefix='/kfpt')
app.register_blueprint(local_dialect_bp, url_prefix='/kfpt')
app.register_blueprint(fast_interaction_bp, url_prefix='/kfpt')
app.register_blueprint(speaker_enrollment_bp, url_prefix='/kfpt')
app.register_blueprint(asrc_transcription_bp, url_prefix='/kfpt')
app.register_blueprint(realtime_ast_bp, url_prefix='/kfpt')
app.register_blueprint(pri_iat_bp, url_prefix='/kfpt')
app.register_blueprint(pri_tts_bp, url_prefix='/kfpt')
app.register_blueprint(tools_bp, url_prefix='/kfpt/tools')


@app.route('/kfpt/')
def index():
    """渲染主页"""
    from config import ui_config
    return render_template('index.html', show_global_api_config=ui_config.SHOW_GLOBAL_API_CONFIG)


@app.route('/kfpt/multilingual')
def multilingual():
    """渲染多语种转写页面"""
    return render_template('private/multilingual.html')


@app.route('/kfpt/dialect')
def dialect():
    """渲染多方言转写页面"""
    return render_template('online/dialect.html')


@app.route('/kfpt/synthesis')
def synthesis():
    """渲染语音合成页面"""
    return render_template('online/synthesis.html')


@app.route('/kfpt/comprehensive-interaction')
def comprehensive_interaction():
    """渲染在线综合体验页面。"""
    return render_template('online/comprehensive_interaction.html')


@app.route('/kfpt/synthesis/basic')
def synthesis_basic():
    """渲染在线语音合成基础页面"""
    return render_template('online/synthesis_basic.html')


@app.route('/kfpt/super_smart_tts')
def super_smart_tts():
    """渲染超拟人合成页面"""
    return render_template('online/super_smart_tts.html')


@app.route('/kfpt/language_detection')
def language_detection():
    """渲染多语种识别页面"""
    return render_template('language_detection.html')


@app.route('/kfpt/realtime')
def realtime():
    """渲染实时转写页面"""
    from config import ui_config
    return render_template('online/realtime.html', show_global_api_config=ui_config.SHOW_GLOBAL_API_CONFIG)


@app.route('/kfpt/rtasr_llm')
def rtasr_llm():
    """渲染实时转写（大模型）页面"""
    from config import ui_config
    return render_template('online/rtasr_llm.html', show_global_api_config=ui_config.SHOW_GLOBAL_API_CONFIG)


@app.route('/kfpt/image-understanding')
def image_understanding():
    """渲染图片理解页面"""
    from config import ui_config
    return render_template('online/image_understanding.html', show_global_api_config=ui_config.SHOW_GLOBAL_API_CONFIG)


@app.route('/kfpt/api/image-understanding/fetch-image', methods=['POST'])
def fetch_image_for_understanding():
    """图片链接转 base64，避免浏览器跨域限制影响调试。"""
    data = request.get_json(silent=True) or {}
    image_url = (data.get('url') or '').strip()
    parsed = urlparse(image_url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        return jsonify({'success': False, 'message': '请输入有效的 http/https 图片链接'}), 400

    try:
        req = Request(
            image_url,
            headers={
                'User-Agent': 'Mozilla/5.0 image-understanding-demo',
                'Accept': 'image/*,*/*;q=0.8',
            },
        )
        with urlopen(req, timeout=12) as resp:
            content_type = resp.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
            body = resp.read(10 * 1024 * 1024 + 1)
        if len(body) > 10 * 1024 * 1024:
            return jsonify({'success': False, 'message': '图片不能超过 10MB'}), 400
        if content_type and not content_type.startswith('image/'):
            return jsonify({'success': False, 'message': '链接返回的内容不是图片'}), 400
        return jsonify({
            'success': True,
            'base64': base64.b64encode(body).decode('ascii'),
            'mime': content_type or 'image/*',
            'bytes': len(body),
        })
    except Exception as exc:
        return jsonify({'success': False, 'message': str(exc)}), 502


@app.route('/kfpt/api/config', methods=['GET'])
def get_config():
    """获取当前配置的API凭证状态"""
    service = request.args.get('service', '')
    
    # 私有化服务列表，这些服务不需要在线服务的鉴权
    private_services = [
        'pri_iat', 'pri_tts', 'asrc_transcription', 'local_dialect', 
        'multilingual', 'realtime_ast', 'speaker_enrollment'
    ]
    
    # 默认响应结构
    response = {
        'transcribe': {'appid_configured': False, 'secret_key_configured': False},
        'synthesis': {'appid_configured': False, 'api_key_configured': False, 'apisecret_configured': False},
        'tts': {'appid_configured': False, 'key_configured': False, 'secret_configured': False}
    }
    
    # 如果是私有化服务，直接返回默认结构（跳过检查）
    if service in private_services:
        return jsonify(response)

    try:
        transcribe_creds = get_transcribe_credentials('transcribe')
        response['transcribe'] = {
            'appid_configured': bool(transcribe_creds.get('appid')),
            'secret_key_configured': bool(transcribe_creds.get('secret_key'))
        }
    except Exception as e:
        print(f"Error getting transcribe credentials: {e}")

    try:
        # 注意：必须传入 'tts' 参数
        synthesize_creds = get_synthesis_credentials('tts')
        response['synthesis'] = {
            'appid_configured': bool(synthesize_creds.get('appid')),
            'api_key_configured': bool(synthesize_creds.get('api_key')),
            'apisecret_configured': bool(synthesize_creds.get('api_secret'))
        }
        response['tts'] = {
            'appid_configured': bool(synthesize_creds.get('appid')),
            'key_configured': bool(synthesize_creds.get('api_key')),
            'secret_configured': bool(synthesize_creds.get('api_secret'))
        }
    except Exception as e:
        print(f"Error getting synthesis credentials: {e}")
    
    return jsonify(response)


@app.route('/kfpt/iat')
def iat():
    """渲染语音听写页面"""
    from config import ui_config
    return render_template('online/iat.html', show_global_api_config=ui_config.SHOW_GLOBAL_API_CONFIG)


@app.route('/kfpt/test-protocol')
def test_protocol():
    """渲染协议测试页面"""
    return render_template('test_protocol.html')

@app.route('/kfpt/file_transcription')
def file_transcription_page():
    return render_template('online/file_transcription.html')


@app.route('/kfpt/fast-interaction')
def fast_interaction():
    """极速交互页面"""
    return render_template('online/fast_interaction.html')

@app.route('/kfpt/speaker-enrollment')
def speaker_enrollment():
    """声纹注册页面"""
    return render_template('private/speaker_enrollment.html')
@app.route('/kfpt/asrc-transcription')
def asrc_transcription():
    """渲染ASRC转写页面"""
    return render_template('private/asrc_transcription.html')


@app.route('/kfpt/pri-tts')
def pri_tts():
    """渲染私有化语音合成页面"""
    return render_template('private/pri_tts.html')

@app.route('/kfpt/tools/compare')
def tools_compare():
    """渲染识别对比页面"""
    return render_template('tools/compare.html')


# 添加根路径重定向到kfpt
@app.route('/')
def root_redirect():
    """根路径重定向到kfpt主页"""
    from flask import redirect
    return redirect('/kfpt/')


def start_websocket_server():
    """启动WebSocket服务器"""
    try:
        ws_server = RealtimeTranscriptionServer()
        asyncio.run(ws_server.start_server())
    except Exception as e:
        print(f"WebSocket服务器启动失败: {e}")

if __name__ == '__main__':
    # 解析命令行参数
    parser = argparse.ArgumentParser(description='语音服务平台')
    parser.add_argument('--host', type=str, default=server_config.FLASK_HOST,
                       help=f'服务器主机地址 (默认: {server_config.FLASK_HOST})')
    parser.add_argument('--port', type=int, default=server_config.FLASK_PORT,
                       help=f'服务器端口 (默认: {server_config.FLASK_PORT})')
    parser.add_argument('--debug', action='store_true',
                       help='启用调试模式')
    
    args = parser.parse_args()
    
    # 使用命令行参数或配置文件中的值
    host = args.host
    port = args.port
    debug = args.debug or os.getenv('FLASK_DEBUG', 'False').lower() == 'true'
    
    # 只在主进程中启动WebSocket服务器（避免Flask debug模式重复启动）
    if os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        ws_thread = threading.Thread(target=start_websocket_server, daemon=True)
        ws_thread.start()
        print(f"WebSocket服务器启动在端口 8765")
    
    print(f"启动Flask应用: http://{host}:{port}")
    socketio.run(app, host=host, port=port, debug=debug,allow_unsafe_werkzeug=True)
