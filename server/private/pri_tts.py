#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
私有化语音合成模块
提供私有化TTS服务的HTTP、WebSocket和gRPC接口
"""

import base64
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
from datetime import datetime

import requests
import websocket
from flask import Blueprint, jsonify, request, send_file
from flask_socketio import emit

# Try to import NativeSpeexDecoder and NativeOpusDecoder
try:
    from .audio_encoder import NativeOpusDecoder, NativeSpeexDecoder
except ImportError:
    try:
        from audio_encoder import NativeOpusDecoder, NativeSpeexDecoder
    except ImportError:
        import sys
        print("[PriTTS] Warning: Could not import NativeSpeexDecoder/NativeOpusDecoder", file=sys.stderr)
        NativeSpeexDecoder = None
        NativeOpusDecoder = None

# 创建蓝图
pri_tts_bp = Blueprint('pri_tts', __name__)

GATEWAY_APIKEY_DEFAULT = "Bearer MmJhNWMyZTEtOTE5YS00ZTM1LTg2Y2QtNmZiNGViMWNiYzRk"

# 支持的语言列表
PRI_TTS_LANGUAGES = {
    'zh-cn': '中文',
    'en-us': '英语'
}

# 发音人列表
PRI_TTS_SPEAKERS = {
    # 中文发音人
    'zh-cn-woman-panting': {'name': '潘婷', 'code': 'panting', 'language': 'zh-cn'},
    'zh-cn-man-panting': {'name': '明哥', 'code': 'mingge', 'language': 'zh-cn'},
    'zh-cn-woman-1': {'name': '中文 - xiaoyan', 'code': 'xiaoyan', 'language': 'zh-cn'},
    'zh-cn-woman-2': {'name': '中文 - aisxping', 'code': 'aisxping', 'language': 'zh-cn'},
    'zh-cn-woman-3': {'name': '中文 - aisjinger', 'code': 'aisjinger', 'language': 'zh-cn'},

    # 英语发音人
    'en-us-woman-1': {'name': '英语 - 女声1', 'code': 'catherine', 'language': 'en-us'},
    'en-us-man-1': {'name': '英语 - 男声1', 'code': 'henry', 'language': 'en-us'},

}


def save_audio_as_wav(audio_data_list, file_path, sample_rate=16000):
    """将base64音频数据列表保存为WAV文件"""
    if not audio_data_list:
        print("没有音频数据可保存")
        return False

    try:
        # 合并所有音频数据
        combined_data = bytearray()
        for audio_data in audio_data_list:
            if isinstance(audio_data, str):
                try:
                    combined_data.extend(base64.b64decode(audio_data))
                except Exception:
                    # 如果不是base64，尝试直接作为bytes处理
                    pass
            elif isinstance(audio_data, (bytes, bytearray)):
                # 如果已经是bytes，直接追加，不再尝试base64解码
                # 除非我们确定它是bytes类型的base64字符串（这种情况较少见，通常是str）
                combined_data.extend(audio_data)

        # 保存为WAV文件
        with wave.open(file_path, 'wb') as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(combined_data)

        print(f"音频已保存到: {file_path}")
        return True
    except Exception as e:
        print(f"保存音频文件失败: {e}")
        return False


def save_audio_as_wav_bytes(audio_data_list, sample_rate=16000):
    if not audio_data_list:
        return None
    buf = io.BytesIO()
    combined_data = bytearray()
    for audio_data in audio_data_list:
        if isinstance(audio_data, str):
            try:
                combined_data.extend(base64.b64decode(audio_data))
            except Exception:
                pass
        elif isinstance(audio_data, (bytes, bytearray)):
             # 直接使用bytes数据，不进行base64解码
            combined_data.extend(audio_data)
            
    with wave.open(buf, 'wb') as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(combined_data)
    return buf.getvalue()


def save_pcm_as_wav_ffmpeg(pcm_data_list, sample_rate=16000):
    """
    使用 ffmpeg 将 PCM 数据转换为 WAV 格式
    """
    if not pcm_data_list:
        return None
        
    # 合并 PCM 数据
    combined_data = bytearray()
    for data in pcm_data_list:
        if isinstance(data, (bytes, bytearray)):
            combined_data.extend(data)
        else:
            # 假设其他类型不应该出现，或者是 base64? 
            # 这里的 pcm_data_list 通常是解码后的 bytes
            pass
            
    if not combined_data:
        return None
        
    try:
        # 创建临时文件
        with tempfile.NamedTemporaryFile(suffix='.pcm', delete=False) as temp_pcm:
            temp_pcm.write(combined_data)
            pcm_path = temp_pcm.name
            
        wav_path = pcm_path.replace('.pcm', '.wav')
        
        # 调用 ffmpeg
        # -f s16le: signed 16-bit little endian
        # -ar: sample rate
        # -ac: channels (1)
        cmd = [
            'ffmpeg', '-f', 's16le', '-ar', str(sample_rate), '-ac', '1', 
            '-i', pcm_path, '-y', wav_path
        ]
        
        # print(f"Executing ffmpeg: {' '.join(cmd)}")
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        
        # 读取生成的 WAV
        if os.path.exists(wav_path):
            with open(wav_path, 'rb') as f:
                wav_bytes = f.read()
                
            # 清理
            os.remove(pcm_path)
            os.remove(wav_path)
            
            return wav_bytes
        else:
            print("ffmpeg output file not found")
            if os.path.exists(pcm_path): os.remove(pcm_path)
            return None
            
    except subprocess.CalledProcessError as e:
        print(f"ffmpeg conversion failed: {e}")
        if os.path.exists(pcm_path): os.remove(pcm_path)
        return None
    except Exception as e:
        print(f"Error in save_pcm_as_wav_ffmpeg: {e}")
        if os.path.exists(pcm_path): os.remove(pcm_path)
        return None



def parse_streaming_response(response_text):
    """解析流式响应（多个JSON拼接的字符串）"""
    if not response_text:
        return []

    json_list = []
    for line in response_text.strip().split('\n'):
        if line.strip():
            try:
                json_list.append(json.loads(line))
            except json.JSONDecodeError as e:
                print(f"JSON解析错误: {e}, 行内容: {line}")

    return json_list


def call_tts_http_api(server_config, synthesis_params):
    """调用私有化TTS HTTP接口"""
    try:
        # 优先使用显式提供的完整HTTP地址
        url = synthesis_params.get('http_url')
        if not url:
            url = f"http://{server_config['host']}:{server_config['port']}/createRec"

        # 构建请求参数
        # 处理 audio_coding，确保 speex-wb 带有 quality 参数
        req_audio_coding = synthesis_params.get('audio_coding', 'raw')
        if req_audio_coding == 'speex-wb':
            req_audio_coding = 'speex-wb;7'
        elif req_audio_coding == 'opus-wb':
            req_audio_coding = 'opus' # Server usually expects 'opus' + sample_rate

        payload = {
            "sessionParam": {
                "sid": synthesis_params.get('session_id', f"tts_{int(time.time())}"),
                "sample_rate": str(synthesis_params.get('sample_rate', 16000)),
                "frame_size": str(synthesis_params.get('frame_size', 1280)),
                "audio_coding": req_audio_coding,
                "native_voice_name": synthesis_params.get('voice_name', 'yezi'),
                "speed": str(synthesis_params.get('speed', 0)),
                "volume": str(synthesis_params.get('volume', 0)),
                "pitch": str(synthesis_params.get('pitch', 0)),
                "read_number": str(synthesis_params.get('read_number', 0)),
                "read_english": str(synthesis_params.get('read_english', 0)),
                "text_type": str(synthesis_params.get('text_type', 0))
            },
            "text": synthesis_params['text'],
            "endFlag": True
        }

        headers = {
            "Content-Type": "application/json",
            "User-Agent": "PRI-TTS-Demo/1.0.0"
        }
        gateway_apikey = synthesis_params.get('gateway_apikey') or os.getenv('X_GATEWAY_APIKEY') or os.getenv('GATEWAY_APIKEY') or GATEWAY_APIKEY_DEFAULT
        if gateway_apikey:
            headers["x-gateway-apikey"] = gateway_apikey

        print(f"[私有化TTS] 发送HTTP请求到: {url}")
        print(
            f"[私有化TTS] 请求参数: {json.dumps(payload, ensure_ascii=False, indent=2)}")

        # 发送请求，设置超时时间
        timeout = synthesis_params.get('timeout', 30)
        resp = requests.post(url, data=json.dumps(
            payload), headers=headers, timeout=timeout)

        print(f"[私有化TTS] HTTP响应状态码: {resp.status_code}")
        print(f"[私有化TTS] HTTP响应内容: {resp.text[:500]}...")

        if resp.status_code == 200:
            # 解析流式响应
            json_list = parse_streaming_response(resp.text)
            print(f"[私有化TTS] 收到 {len(json_list)} 个响应片段")

            # 收集音频数据
            audio_data_list = []
            for i, response_data in enumerate(json_list):
                print(
                    f"[私有化TTS] 响应片段 {i+1}: {response_data.get('result', {}).keys()}")

                if 'result' in response_data and 'data' in response_data['result']:
                    audio_data_list.append(response_data['result']['data'])

                if response_data.get('result', {}).get('endFlag'):
                    print("[私有化TTS] 合成完成")

            return {
                'success': True,
                'audio_data_list': audio_data_list,
                'response_data': json_list
            }
        else:
            return {
                'success': False,
                'error': f"HTTP请求失败: {resp.status_code} - {resp.text}"
            }

    except requests.exceptions.Timeout:
        return {
            'success': False,
            'error': "请求超时，请检查服务器连接"
        }
    except requests.exceptions.ConnectionError:
        return {
            'success': False,
            'error': "连接失败，请检查服务器地址和端口"
        }
    except Exception as e:
        return {
            'success': False,
            'error': f"HTTP接口调用错误: {str(e)}"
        }


def call_tts_websocket_api(server_config, synthesis_params):
    """调用私有化TTS WebSocket接口"""
    try:
        ws_url = synthesis_params.get(
            'ws_url') or f"ws://{server_config['host']}:{server_config['port']}/createRec"

        # 用于收集结果的变量
        audio_data_list = []
        error_info = None
        connection_closed = False

        def on_message(ws, message):
            nonlocal audio_data_list, error_info, connection_closed
            try:
                msg = json.loads(message)
                print(
                    f"[私有化TTS] 收到WebSocket响应: {msg.get('result', {}).keys() if 'result' in msg else msg.keys()}")

                result_obj = msg.get("result") if isinstance(
                    msg.get("result"), dict) else None
                data_field = (result_obj or msg).get("data")
                end_flag = (result_obj or msg).get("endFlag")

                if data_field:
                    audio_data_list.append(data_field)
                    print(f"[私有化TTS] 收到音频数据片段，当前共 {len(audio_data_list)} 个片段")

                if end_flag:
                    print("[私有化TTS] WebSocket合成完成")
                    connection_closed = True
                    ws.close()
            except Exception as e:
                print(f"[私有化TTS] WebSocket消息处理错误: {e}")
                error_info = f"消息处理错误: {str(e)}"

        def on_error(ws, error):
            nonlocal error_info, connection_closed
            print(f"[私有化TTS] WebSocket错误: {error}")
            error_info = f"WebSocket错误: {str(error)}"
            connection_closed = True

        def on_close(ws, close_status_code, close_msg):
            nonlocal connection_closed
            print("[私有化TTS] WebSocket连接已关闭")
            connection_closed = True

        def on_open(ws):
            print("[私有化TTS] WebSocket连接已建立")

            # 发送语音合成请求
            request = {
                "sessionParam": {
                    "sid": synthesis_params.get('session_id', f"tts_{int(time.time())}"),
                    "sample_rate": str(synthesis_params.get('sample_rate', 16000)),
                    "frame_size": str(synthesis_params.get('frame_size', 1280)),
                    "audio_coding": synthesis_params.get('audio_coding', 'raw'),
                    "native_voice_name": synthesis_params.get('voice_name', 'panting'),
                    "speed": str(synthesis_params.get('speed', 0)),
                    "volume": str(synthesis_params.get('volume', 0)),
                    "pitch": str(synthesis_params.get('pitch', 0)),
                    "read_number": str(synthesis_params.get('read_number', 0)),
                    "read_english": str(synthesis_params.get('read_english', 0)),
                    "text_type": str(synthesis_params.get('text_type', 0))
                },
                "text": synthesis_params['text'],
                "endFlag": True
            }

            print(
                f"[私有化TTS] 发送WebSocket请求: {json.dumps(request, ensure_ascii=False)}")
            ws.send(json.dumps(request))

        # 创建WebSocket连接
        print(f"[私有化TTS] 正在连接WebSocket URL: {ws_url}")
        ws = websocket.WebSocketApp(ws_url,
                                    on_open=on_open,
                                    on_message=on_message,
                                    on_error=on_error,
                                    on_close=on_close)

        # 启动WebSocket连接线程（启用Ping保活）
        wst = threading.Thread(target=lambda: ws.run_forever(
            ping_interval=20, ping_timeout=10))
        wst.daemon = True
        wst.start()

        # 等待连接关闭或超时
        timeout = synthesis_params.get('timeout', 120)
        start_time = time.time()
        print(f"[私有化TTS] 等待WebSocket结果，超时时间: {timeout}秒")

        while not connection_closed and time.time() - start_time < timeout:
            time.sleep(0.1)

        if not connection_closed:
            print("[私有化TTS] WebSocket请求超时")
            if ws.sock and ws.sock.connected:
                ws.close()
            return {
                'success': False,
                'error': "WebSocket请求超时"
            }

        if error_info:
            return {
                'success': False,
                'error': error_info
            }

        return {
            'success': True,
            'audio_data_list': audio_data_list
        }

    except Exception as e:
        return {
            'success': False,
            'error': f"WebSocket接口调用错误: {str(e)}"
        }


@pri_tts_bp.route('/api/pri-tts/test-connection', methods=['POST'])
def test_connection():
    """测试私有化TTS服务连接"""
    try:
        data = request.json
        server_url = data.get('server_url')
        protocol = data.get('protocol')
        if not server_url:
            return jsonify({'error': '请提供完整服务地址 server_url'}), 400

        # 构造一个最小测试请求负载
        test_payload = {
            "sessionParam": {
                "sid": "test_connection",
                "sample_rate": "16000",
                "frame_size": "1280",
                "audio_coding": "raw",
                "native_voice_name": "panting",
                "speed": "0",
                "volume": "0",
                "pitch": "0",
                "text_type": "0"
            },
            "text": "测试",
            "endFlag": True
        }

        headers = {"Content-Type": "application/json",
                   "User-Agent": "PRI-TTS-Test/1.0.0"}
        gateway_apikey = os.getenv('X_GATEWAY_APIKEY') or os.getenv('GATEWAY_APIKEY') or GATEWAY_APIKEY_DEFAULT
        if gateway_apikey:
            headers["x-gateway-apikey"] = gateway_apikey

        print(f"[私有化TTS] 测试连接到: {server_url}")

        if protocol == 'http' or server_url.startswith('http://') or server_url.startswith('https://'):
            resp = requests.post(server_url, data=json.dumps(
                test_payload), headers=headers, timeout=10)
            if resp.status_code == 200:
                return jsonify({'success': True, 'message': 'HTTP连接成功'})
            return jsonify({'success': False, 'error': f'HTTP响应错误: {resp.status_code}'}), 400
        elif protocol == 'websocket' or server_url.startswith('ws://') or server_url.startswith('wss://'):
            try:
                ws = websocket.create_connection(server_url, timeout=10)
                ws.send(json.dumps(test_payload))
                # 简单等待响应或直接关闭
                try:
                    ws.settimeout(5)
                    _ = ws.recv()
                except Exception:
                    pass
                ws.close()
                return jsonify({'success': True, 'message': 'WebSocket连接成功'})
            except Exception as e:
                return jsonify({'success': False, 'error': f'WebSocket测试失败: {str(e)}'}), 400
        else:
            return jsonify({'success': False, 'error': '未知协议，请使用 http/https 或 ws/wss'}), 400

    except requests.exceptions.Timeout:
        return jsonify({
            'success': False,
            'error': '连接超时，请检查服务器地址和端口'
        }), 400
    except requests.exceptions.ConnectionError:
        return jsonify({
            'success': False,
            'error': '连接失败，请检查服务器地址和端口'
        }), 400
    except Exception as e:
        return jsonify({
            'success': False,
            'error': f'测试连接失败: {str(e)}'
        }), 500


@pri_tts_bp.route('/api/pri-tts/languages', methods=['GET'])
def get_languages():
    """获取支持的语言列表"""
    return jsonify({
        'languages': [{'code': code, 'name': name} for code, name in PRI_TTS_LANGUAGES.items()]
    })


@pri_tts_bp.route('/api/pri-tts/speakers', methods=['GET'])
def get_speakers():
    """获取支持的发音人列表"""
    language = request.args.get('language', 'zh-cn')

    # 语言代码映射
    language_mapping = {
        'zh': 'zh-cn',
        'en': 'en-us',
        'ja': 'ja-jp',
        'ko': 'ko-kr',
        'fr': 'fr-fr',
        'de': 'de-de',
        'es': 'es-es',
        'ru': 'ru-ru',
        'it': 'it-it'
    }

    # 获取完整语言代码
    full_language = language_mapping.get(language, language)

    # 根据语言筛选发音人
    speakers = []
    for speaker_id, speaker_info in PRI_TTS_SPEAKERS.items():
        if speaker_info['language'] == full_language:
            speakers.append({
                'code': speaker_id,
                'name': speaker_info['name'],
                'voice_code': speaker_info['code']
            })

    return jsonify({'speakers': speakers})


@pri_tts_bp.route('/api/pri-tts/synthesize', methods=['POST'])
def synthesize():
    """处理私有化语音合成请求"""
    try:
        data = request.json

        # 兼容两种传参：
        # 1) 旧版: server_config + protocol
        # 2) 新版: server_url（包含协议、主机、端口与路径）
        server_url = data.get('server_url')
        server_config = data.get('server_config', {})
        if not server_url and (not server_config.get('host') or not server_config.get('port')):
            return jsonify({'error': '请提供完整服务地址 server_url 或服务器配置'}), 400

        # 获取发音人的实际code
        speaker_id = data.get('speaker', 'zh-cn-man-panting')
        voice_name = 'panting'
        if speaker_id in PRI_TTS_SPEAKERS:
            voice_name = PRI_TTS_SPEAKERS[speaker_id]['code']

        # 构建合成参数
        synthesis_params = {
            'text': data['text'],
            'voice_name': voice_name,
            'speed': data.get('speed', 0),
            'volume': data.get('volume', 0),
            'pitch': data.get('pitch', 0),
            'sample_rate': data.get('sample_rate', 16000),
            'frame_size': data.get('frame_size', 1280),
            'audio_coding': data.get('audio_coding', 'raw'),
            'read_number': data.get('read_number', 0),
            'read_english': data.get('read_english', 0),
            'text_type': data.get('text_type', 0),
            'session_id': data.get('session_id', f"tts_{int(time.time())}"),
            'timeout': data.get('timeout', 120)
        }
        if 'gateway_apikey' in data:
            synthesis_params['gateway_apikey'] = data['gateway_apikey']

        print(f"[私有化TTS] 开始合成，文本长度: {len(synthesis_params['text'])}字符")
        print(f"[私有化TTS] 使用发音人: {voice_name}")

        # 根据协议类型调用相应的API
        # 根据传入的server_url自动判定协议
        protocol = data.get('protocol')
        if server_url and not protocol:
            if server_url.startswith('ws://') or server_url.startswith('wss://'):
                protocol = 'websocket'
                synthesis_params['ws_url'] = server_url
            elif server_url.startswith('http://') or server_url.startswith('https://'):
                protocol = 'http'
                synthesis_params['http_url'] = server_url
            else:
                return jsonify({'error': '未知协议，请使用 http/https 或 ws/wss'}), 400
        elif protocol == 'websocket' and server_url:
            synthesis_params['ws_url'] = server_url
        elif protocol == 'http' and server_url:
            synthesis_params['http_url'] = server_url

        if protocol == 'websocket':
            result = call_tts_websocket_api(server_config, synthesis_params)
        else:
            result = call_tts_http_api(server_config, synthesis_params)

        if not result['success']:
            return jsonify({'error': result['error']}), 500

        audio_data_list = result['audio_data_list']
        if not audio_data_list:
            return jsonify({'error': '未收到音频数据'}), 500

        # 1. 获取原始音频数据（用于下载原始流）
        # API返回的是base64字符串列表，先将其解码并拼接
        original_audio_bytes = b''
        decoded_chunks = []
        for encoded_b64 in audio_data_list:
            chunk = base64.b64decode(encoded_b64) if isinstance(encoded_b64, (str, bytes)) else encoded_b64
            original_audio_bytes += chunk
            decoded_chunks.append(chunk)

        print(f"[私有化TTS] 原始音频总大小: {len(original_audio_bytes)} 字节")
        if len(original_audio_bytes) > 0:
            print(f"[私有化TTS] 原始音频前32字节: {original_audio_bytes[:32].hex()}")


        # 2. 准备用于生成WAV的PCM数据
        pcm_data_list = decoded_chunks # 默认为原始数据（如果是raw pcm）
        
                # Check if we need to decode Speex
        audio_coding = synthesis_params.get('audio_coding', 'raw')
        sample_rate = synthesis_params.get('sample_rate', 16000)
        
        # Determine correct Speex mode based on sample rate if coding is generic 'speex'
        if audio_coding == 'speex':
             if str(sample_rate) == '16000':
                 audio_coding = 'speex-wb'
                 print(f"[私有化TTS] 根据采样率16k自动调整Speex模式为宽带 (speex-wb)")

        # 标记是否使用了 XF 定制 Speex/Opus 解码
        using_xf_codec = False

        if audio_coding in ['speex', 'speex-wb']:
            if not NativeSpeexDecoder:
                return jsonify({'error': '服务器缺少 speexdsp 库或 libspeex，无法解码 Speex 音频'}), 500
                
            print(f"[私有化TTS] 检测到Speex编码 ({audio_coding})，开始解码...", file=sys.stderr)
            
            # Auto-detect XF framing
            # XF framing: [Flag Byte] [Payload] ...
            # WB (16k) Flag: 60 (0x3C)
            # NB (8k) Flag: 38 (0x26)
            is_xf_made = False
            is_raw_xf = False # New flag for raw frames without flag byte
            
            first_byte = original_audio_bytes[0] if len(original_audio_bytes) > 0 else 0
            total_len = len(original_audio_bytes)
            
            # XF Speex-WB Q7: 60 bytes payload + 1 byte flag = 61 bytes
            # XF Speex-NB Q7: 38 bytes payload + 1 byte flag = 39 bytes
            
            if audio_coding == 'speex-wb':
                if first_byte == 60:
                    is_xf_made = True
                    print(f"[私有化TTS] 检测到 XF Speex-WB 帧头 (0x3C)，使用 XF 定制模式解码 (带Flag)", file=sys.stderr)
                elif total_len > 0 and total_len % 60 == 0:
                     # Likely raw frames without flag
                     is_xf_made = True
                     is_raw_xf = True
                     print(f"[私有化TTS] 未检测到 XF 帧头 (0x{first_byte:X}) 但数据长度 ({total_len}) 是 60 的倍数，判定为 Raw XF Speex-WB", file=sys.stderr)
            elif audio_coding == 'speex':
                if first_byte == 38:
                    is_xf_made = True
                    print(f"[私有化TTS] 检测到 XF Speex-NB 帧头 (0x26)，使用 XF 定制模式解码 (带Flag)", file=sys.stderr)
                elif total_len > 0 and total_len % 38 == 0:
                     # Likely raw frames without flag
                     is_xf_made = True
                     is_raw_xf = True
                     print(f"[私有化TTS] 未检测到 XF 帧头 (0x{first_byte:X}) 但数据长度 ({total_len}) 是 38 的倍数，判定为 Raw XF Speex-NB", file=sys.stderr)
            
            if not is_xf_made:
                print(f"[私有化TTS] 未检测到 XF 帧头且长度不匹配，使用标准 Speex 流解码", file=sys.stderr)
            
            # Debug: Log first few bytes to check framing
            if len(original_audio_bytes) >= 10:
                header_bytes = original_audio_bytes[:10]
                print(f"[私有化TTS] Speex Stream Header: {[b for b in header_bytes]}", file=sys.stderr)
            
            try:
                rate = 16000 if audio_coding == 'speex-wb' else 8000
                
                # 初始化解码器
                # NativeSpeexDecoder constructor doesn't take is_raw_xf, we handle it in decode call via specific method or updated logic
                # Since NativeSpeexDecoder.decode() calls CtypesSpeexDecoderWrapper.decode_xf() if is_xf_made=True
                # We need to pass is_raw_xf info down.
                # Easiest way: pass is_xf_made as True, and then call decode_xf explicitly if we can access the inner decoder.
                
                decoder = NativeSpeexDecoder(rate=rate, quality=7, is_xf_made=is_xf_made)
                
                print(f"[私有化TTS] 开始解码 {len(original_audio_bytes)} 字节数据...", file=sys.stderr)
                
                if is_xf_made and decoder.use_ctypes:
                    # Explicitly call decode_xf with correct flag setting
                    pcm_data = decoder.dec.decode_xf(original_audio_bytes, has_flag=not is_raw_xf)
                else:
                    pcm_data = decoder.decode(original_audio_bytes)
                
                if pcm_data and len(pcm_data) > 0:
                    pcm_data_list = [pcm_data]
                    synthesis_params['sample_rate'] = rate
                    using_xf_codec = True
                    print(f"[私有化TTS] Speex解码完成, 采样率: {rate}Hz, 解码后大小: {len(pcm_data)}B", file=sys.stderr)
                else:
                    return jsonify({'error': 'Speex解码结果为空'}), 500

            except Exception as e:
                print(f"[私有化TTS] Speex解码失败: {e}", file=sys.stderr)
                return jsonify({'error': f'Speex解码失败: {str(e)}'}), 500

        elif audio_coding in ['opus', 'opus-wb']:
            if not NativeOpusDecoder:
                return jsonify({'error': '服务器缺少 opuslib 库，无法解码 Opus 音频'}), 500

            print(f"[私有化TTS] 检测到Opus编码 ({audio_coding})，开始解码 (XF定制模式)...")
            try:
                rate = 16000 if audio_coding == 'opus-wb' else 8000
                
                decoder = NativeOpusDecoder(rate=rate)
                
                print(f"[私有化TTS] 开始解码 {len(original_audio_bytes)} 字节数据...")
                # Use decode_xf explicitly as it's custom framing
                pcm_data = decoder.decode_xf(original_audio_bytes)
                
                if pcm_data and len(pcm_data) > 0:
                    pcm_data_list = [pcm_data]
                    synthesis_params['sample_rate'] = rate
                    using_xf_codec = True
                    print(f"[私有化TTS] Opus解码完成 (XF模式)，采样率: {rate}Hz, 解码后大小: {len(pcm_data)}B")
                else:
                    return jsonify({'error': 'Opus解码结果为空'}), 500
                    
            except Exception as e:
                print(f"[私有化TTS] Opus解码失败: {e}")
                return jsonify({'error': f'Opus解码失败: {str(e)}'}), 500
        
        # 检查是否尝试将未解码的压缩格式保存为WAV
        if audio_coding not in ['raw'] and pcm_data_list == decoded_chunks and audio_coding not in ['speex', 'speex-wb', 'opus', 'opus-wb']:
             print(f"[私有化TTS] Warning: 正在将未解码的格式 '{audio_coding}' 保存为WAV，可能无法播放")

        # 生成 WAV 数据
        wav_bytes = None
        # 使用 standard wave module 保存 PCM (无需 ffmpeg)
        # 只要 pcm_data_list 是 raw pcm bytes (16-bit little endian)，wave 模块就能正确处理
        if using_xf_codec or audio_coding == 'raw':
             wav_bytes = save_audio_as_wav_bytes(
                pcm_data_list, synthesis_params['sample_rate'])
        
        if not wav_bytes:
            return jsonify({'error': '音频文件生成失败'}), 500
        if not wav_bytes:
            return jsonify({'error': '音频文件生成失败'}), 500

        print(f"[私有化TTS] 合成成功，返回JSON (WAV + Raw)，片段数: {len(audio_data_list)}")

        return jsonify({
            'success': True,
            'wav_base64': base64.b64encode(wav_bytes).decode('ascii'),
            'raw_base64': base64.b64encode(original_audio_bytes).decode('ascii'),
            'raw_format': audio_coding,
            'timestamp': int(time.time())
        })

    except Exception as e:
        print(f"[私有化TTS] 合成处理异常: {str(e)}")
        return jsonify({'error': f'合成处理错误: {str(e)}'}), 500


@pri_tts_bp.route('/api/pri-tts/voice-info', methods=['POST'])
def get_voice_info():
    """获取发音人信息（通过OnNotify接口）"""
    try:
        data = request.json
        server_config = data.get('server_config', {})

        if not server_config.get('host') or not server_config.get('port'):
            return jsonify({'error': '请提供服务器地址和端口'}), 400

        # 构建OnNotify请求
        url = f"http://{server_config['host']}:{server_config['port']}/onNotify"
        payload = {
            "type": "voiceInfo",
            "sParam": "",
            "bParam": ""
        }

        headers = {
            "Content-Type": "application/json",
            "User-Agent": "PRI-TTS-VoiceInfo/1.0.0"
        }

        print(f"[私有化TTS] 获取发音人信息: {url}")

        resp = requests.post(url, data=json.dumps(
            payload), headers=headers, timeout=10)

        if resp.status_code == 200:
            response_data = resp.json()

            if response_data.get('errCode') == 0 and response_data.get('sResult'):
                try:
                    voice_info = json.loads(response_data['sResult'])
                    return jsonify({
                        'success': True,
                        'voice_info': voice_info
                    })
                except json.JSONDecodeError:
                    return jsonify({
                        'success': True,
                        'voice_info': response_data['sResult']
                    })
            else:
                return jsonify({
                    'success': False,
                    'error': f"获取发音人信息失败: {response_data.get('errStr', '未知错误')}"
                }), 400
        else:
            return jsonify({
                'success': False,
                'error': f'服务器响应错误: {resp.status_code}'
            }), 400

    except Exception as e:
        return jsonify({
            'success': False,
            'error': f'获取发音人信息失败: {str(e)}'
        }), 500
