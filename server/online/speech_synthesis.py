#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
语音合成模块
提供语音合成功能的API类和路由
"""

import _thread as thread
import base64
import hashlib
import hmac
import json
import logging
import os
import ssl
import struct
import tempfile
import time
import uuid
import wave
from datetime import datetime
from time import mktime
from urllib.parse import urlencode
from wsgiref.handlers import format_date_time

import requests
import websocket
from config import get_api_credentials, get_service_url
from dotenv import load_dotenv
from flask import Blueprint, jsonify, request, send_file
from flask_socketio import emit
from online.tts_speaker_catalog import TTS_LANGUAGES, TTS_SPEAKERS

# 加载环境变量
load_dotenv()

# 创建蓝图
synthesis_bp = Blueprint('synthesis', __name__)

# 帧状态标识
STATUS_FIRST_FRAME = 0  # 第一帧的标识
STATUS_CONTINUE_FRAME = 1  # 中间帧标识
STATUS_LAST_FRAME = 2  # 最后一帧的标识


class Ws_Param(object):
    """语音合成WebSocket参数类"""
    
    def __init__(self, APPID, APIKey, APISecret, Text):
        """
        初始化语音合成参数
        
        Args:
            APPID: 开放平台的AppID
            APIKey: 开放平台的API Key
            APISecret: 开放平台的API Secret
            Text: 要合成的文本
        """
        self.APPID = APPID
        self.APIKey = APIKey
        self.APISecret = APISecret
        self.Text = Text

        # 公共参数(common)
        self.CommonArgs = {"app_id": self.APPID}
        # 业务参数(business)，更多个性化参数可在官网查看
        self.BusinessArgs = {"aue": "raw", "auf": "audio/L16;rate=16000", "vcn": "x4_lingxiaolu_em_v2", "tte": "utf8"}
        self.Data = {"status": 2, "text": str(base64.b64encode(self.Text.encode('utf-8')), "UTF8")}
        #使用小语种须使用以下方式，此处的unicode指的是 utf16小端的编码方式，即"UTF-16LE""
        #self.Data = {"status": 2, "text": str(base64.b64encode(self.Text.encode('utf-16')), "UTF8")}
        
        # print(f"[语音合成] 初始化参数: APPID={self.APPID}, KEY={self.APIKey[:4] if self.APIKey else ''}..., SECRET={self.APISecret[:4] if self.APISecret else ''}...")

    # 生成url
    def create_url(self):
        url = get_service_url('tts')
        # 生成RFC1123格式的时间戳
        now = datetime.now()
        date = format_date_time(mktime(now.timetuple()))

        # 拼接字符串
        signature_origin = "host: " + "ws-api.xfyun.cn" + "\n"
        signature_origin += "date: " + date + "\n"
        signature_origin += "GET " + "/v2/tts " + "HTTP/1.1"
        
        print(f"[语音合成] 签名原始字符串: {signature_origin}")
        
        # 进行hmac-sha256进行加密
        signature_sha = hmac.new(self.APISecret.encode('utf-8'), signature_origin.encode('utf-8'),
                               digestmod=hashlib.sha256).digest()
        signature_sha = base64.b64encode(signature_sha).decode(encoding='utf-8')

        authorization_origin = "api_key=\"%s\", algorithm=\"%s\", headers=\"%s\", signature=\"%s\"" % (
            self.APIKey, "hmac-sha256", "host date request-line", signature_sha)
        authorization = base64.b64encode(authorization_origin.encode('utf-8')).decode(encoding='utf-8')
        
        print(f"[语音合成] 完整认证信息:")
        print(f"[语音合成] APPID: {self.APPID}")
        print(f"[语音合成] APIKey: {self.APIKey}")
        print(f"[语音合成] APISecret: {self.APISecret}")
        print(f"[语音合成] Date: {date}")
        print(f"[语音合成] Authorization: {authorization}")
        
        # 将请求的鉴权参数组合为字典
        v = {
            "authorization": authorization,
            "date": date,
            "host": "ws-api.xfyun.cn"
        }
        # 拼接鉴权参数，生成url
        url = url + '?' + urlencode(v)
        print(f"[语音合成] WebSocket URL: {url}")
        return url


def synthesize_speech(data):
    """调用语音合成API
    
    Args:
        data: 包含合成参数的字典
        
    Returns:
        (audio_file_path, error): 音频文件路径和错误信息的元组
    """
    try:
        # 创建临时文件路径
        temp_fd, audio_file_path = tempfile.mkstemp(suffix='.pcm', prefix='tts_')
        os.close(temp_fd)  # 关闭文件描述符，但保留文件路径
        print(f"[语音合成] 创建临时文件: {audio_file_path}")
        
        print(f"[语音合成] 开始处理合成请求，文本长度: {len(data['text'])}字符")
        
        # 创建合成参数
        wsParam = Ws_Param(
            APPID=data['appid'],
            APIKey=data['apikey'],
            APISecret=data['apisecret'],
            Text=data['text']
        )
        
        # 设置发音人
        if 'vcn' in data:
            wsParam.BusinessArgs['vcn'] = data['vcn']
            print(f"[语音合成] 使用发音人: {data['vcn']}")
        elif 'speaker' in data:
            wsParam.BusinessArgs['vcn'] = data['speaker']
            print(f"[语音合成] 使用发音人: {data['speaker']}")
        
        # 设置音频格式
        if 'aue' in data:
            wsParam.BusinessArgs['aue'] = data['aue']
        
        # 设置音频采样率
        if 'auf' in data:
            wsParam.BusinessArgs['auf'] = data['auf']
            
        # 设置语速（speed）- 取值范围：[0,100]，默认为50
        if 'speed' in data:
            try:
                speed = int(data['speed'])
                if 0 <= speed <= 100:
                    wsParam.BusinessArgs['speed'] = speed
                    print(f"[语音合成] 设置语速: {speed}")
            except (ValueError, TypeError):
                print(f"[语音合成] 语速参数无效: {data['speed']}")
        
        # 设置音量（volume）- 取值范围：[0,100]，默认为50
        if 'volume' in data:
            try:
                volume = int(data['volume'])
                if 0 <= volume <= 100:
                    wsParam.BusinessArgs['volume'] = volume
                    print(f"[语音合成] 设置音量: {volume}")
            except (ValueError, TypeError):
                print(f"[语音合成] 音量参数无效: {data['volume']}")
        
        # 设置音调（pitch）- 取值范围：[0,100]，默认为50
        if 'pitch' in data:
            try:
                pitch = int(data['pitch'])
                if 0 <= pitch <= 100:
                    wsParam.BusinessArgs['pitch'] = pitch
                    print(f"[语音合成] 设置音调: {pitch}")
            except (ValueError, TypeError):
                print(f"[语音合成] 音调参数无效: {data['pitch']}")
                
        # 设置音频格式（format）- 如果前端传递了format参数
        if 'format' in data:
            format_value = data['format'].lower()
            if format_value == 'wav':
                # 讯飞API要求WAV格式使用特定编码
                wsParam.BusinessArgs['aue'] = 'raw'  # 使用raw编码器生成PCM格式
                wsParam.BusinessArgs['sfl'] = 1      # 设置为生成wav格式
                print(f"[语音合成] 设置音频格式: WAV (使用raw编码器)")
            elif format_value == 'pcm':
                wsParam.BusinessArgs['aue'] = 'raw'
                print(f"[语音合成] 设置音频格式: PCM")
            
            # 确保音频采样率设置正确
            if 'auf' not in wsParam.BusinessArgs or not wsParam.BusinessArgs['auf']:
                wsParam.BusinessArgs['auf'] = 'audio/L16;rate=16000'
                print(f"[语音合成] 设置默认音频采样率: 16000Hz")
        
        # 音频数据和错误信息
        audio_data = bytearray()
        error_info = None
        connection_closed = False
        
        # WebSocket回调函数
        def on_message(ws, message):
            """处理WebSocket消息"""
            nonlocal audio_data, error_info, connection_closed
            try:
                message_json = json.loads(message)
                code = message_json.get("code", -1)
                sid = message_json.get("sid", "")
                
                print(f"[语音合成] 收到响应: code={code}, sid={sid}")
                
                if code != 0:
                    error_msg = message_json.get('message', '未知错误')
                    print(f"[语音合成] 合成失败: {error_msg} (code: {code})")
                    print(f"[语音合成] 完整错误信息: {message_json}")
                    # 当错误码为11200时，返回完整的错误信息
                    if code == 11200:
                        error_info = json.dumps(message_json, ensure_ascii=False)
                    else:
                        error_info = f"合成失败: {error_msg} (code: {code})"
                    # 设置连接关闭标志，让主线程能够检测到错误并返回
                    connection_closed = True
                    ws.close()
                    return
                
                # 获取音频数据
                data = message_json.get("data", {})
                audio_base64 = data.get("audio", "")
                status = data.get("status", 0)
                
                print(f"[语音合成] 数据状态: {status}, 音频数据长度: {len(audio_base64) if audio_base64 else 0}字节")
                
                if audio_base64:
                    try:
                        audio_binary = base64.b64decode(audio_base64)
                        # 验证解码后的音频数据
                        if len(audio_binary) == 0:
                            print(f"[WARNING] 解码后的音频数据为空")
                        elif len(audio_binary) % 2 != 0:
                            print(f"[WARNING] 音频数据长度不是偶数: {len(audio_binary)}字节，可能格式问题")
                        
                        audio_data.extend(audio_binary)
                        print(f"[语音合成] 接收音频数据: {len(audio_binary)} 字节, 状态: {status}")
                    except Exception as decode_error:
                        print(f"[语音合成] base64解码失败: {decode_error}")
                        print(f"[语音合成] 原始base64数据: {audio_base64[:100]}...")
                        error_info = f"音频数据解码失败: {decode_error}"
                        connection_closed = True
                        ws.close()
                        return
                
                # 检查是否为最后一帧
                if status == 2:
                    print(f"[语音合成] 接收完成，总音频数据: {len(audio_data)} 字节")
                    
                    # 先保存音频文件，再关闭连接
                    try:
                        if len(audio_data) > 0:
                            with open(audio_file_path, 'wb') as f:
                                f.write(audio_data)
                            print(f"[语音合成] 合成成功，音频数据大小: {len(audio_data)}字节")
                            print(f"[语音合成] 音频文件保存至: {audio_file_path}")
                            
                            # 验证文件是否保存成功
                            if os.path.exists(audio_file_path):
                                file_size = os.path.getsize(audio_file_path)
                                print(f"[语音合成] 文件保存验证: 大小={file_size}字节")
                                if file_size == 0:
                                    error_info = "音频文件保存后为空"
                            else:
                                error_info = "音频文件保存失败，文件不存在"
                        else:
                            error_info = "未接收到音频数据"
                            print(f"[语音合成] 错误: 未接收到音频数据")
                    except Exception as save_error:
                        print(f"[语音合成] 保存音频文件失败: {save_error}")
                        error_info = f"保存音频文件失败: {save_error}"
                    
                    # 最后关闭连接
                    connection_closed = True
                    ws.close()
                    
            except Exception as e:
                print(f"[语音合成] 处理消息异常: {e}")
                print(f"[语音合成] 原始消息: {message}")
                error_info = f"处理消息异常: {e}"
                ws.close()
        
        def on_error(ws, error):
            nonlocal error_info
            print(f"[语音合成] WebSocket错误: {str(error)}")
            error_info = f"WebSocket错误: {str(error)}"
        
        def on_close(ws, close_status_code=None, close_msg=None):
            nonlocal connection_closed
            print(f"[语音合成] WebSocket连接已关闭")
            connection_closed = True
        
        def on_open(ws):
            print(f"[语音合成] WebSocket连接已建立，准备发送数据")
            def run(*args):
                d = {
                    "common": wsParam.CommonArgs,
                    "business": wsParam.BusinessArgs,
                    "data": wsParam.Data,
                }
                print(f"[语音合成] 发送的完整请求参数:")
                print(f"[语音合成] Common: {wsParam.CommonArgs}")
                print(f"[语音合成] Business: {wsParam.BusinessArgs}")
                print(f"[语音合成] Data: {wsParam.Data}")
                d = json.dumps(d)
                # 不打印包含音频编码的JSON数据，避免日志过长
                ws.send(d)
                
            thread.start_new_thread(run, ())
        
        # 创建WebSocket连接
        websocket.enableTrace(False)
        wsUrl = wsParam.create_url()
        ws = websocket.WebSocketApp(
            wsUrl,
            on_message=on_message,
            on_error=on_error,
            on_close=on_close
        )
        ws.on_open = on_open
        
        # 启动WebSocket连接
        import threading
        print(f"[语音合成] 启动WebSocket连接线程")
        ws_thread = threading.Thread(target=ws.run_forever, kwargs={"sslopt": {"cert_reqs": ssl.CERT_NONE}})
        ws_thread.daemon = True
        ws_thread.start()
        
        # 等待连接关闭或超时
        timeout = 30  # 30秒超时
        start_time = time.time()
        print(f"[语音合成] 等待合成结果，超时时间: {timeout}秒")
        while not connection_closed and time.time() - start_time < timeout:
            time.sleep(0.1)
        
        elapsed = time.time() - start_time
        print(f"[语音合成] 等待结束，耗时: {elapsed:.2f}秒, 连接状态: {'已关闭' if connection_closed else '未关闭'}")
        
        if not connection_closed:
            print(f"[语音合成] 合成请求超时")
            return None, "语音合成超时"
        
        if error_info:
            print(f"[语音合成] 合成失败: {error_info}")
            return None, error_info
        
        # 验证音频文件是否存在
        if not os.path.exists(audio_file_path):
            print(f"[语音合成] 音频文件不存在: {audio_file_path}")
            return None, f"音频文件生成失败: 文件不存在 {audio_file_path}"
        
        # 验证文件大小
        file_size = os.path.getsize(audio_file_path)
        if file_size == 0:
            print(f"[语音合成] 音频文件为空: {audio_file_path}")
            return None, "音频文件生成失败: 文件为空"
        
        # 验证音频数据格式
        try:
            with open(audio_file_path, 'rb') as f:
                audio_content = f.read()
            
            # 检查是否为有效的PCM数据（简单的格式检查）
            if len(audio_content) < 44:  # WAV文件头最小长度
                print(f"[语音合成] 音频数据过短: {len(audio_content)}字节")
            elif audio_content[:4] == b'RIFF':
                print(f"[语音合成] 检测到WAV文件格式")
            else:
                print(f"[语音合成] 检测到原始PCM数据格式")
                
        except Exception as validation_error:
            print(f"[语音合成] 音频文件验证失败: {validation_error}")
        
        print(f"[语音合成] 音频文件验证通过: {audio_file_path}, 大小: {file_size} 字节")
        return audio_file_path, None
        
    except Exception as e:
        print(f"[语音合成] 处理异常: {str(e)}")
        return None, f"合成处理错误: {str(e)}"


def pcm_to_wav(pcm_file, sample_rate=16000):
    """将PCM格式转换为WAV格式
    
    Args:
        pcm_file: PCM文件路径
        sample_rate: 采样率，默认为16000Hz
        
    Returns:
        wav_file: WAV文件路径
    """
    # 创建WAV文件路径
    wav_file = pcm_file.replace('.pcm', '.wav')
    if wav_file == pcm_file:
        wav_file = pcm_file + '.wav'
    
    # 读取PCM文件
    with open(pcm_file, 'rb') as f:
        pcm_data = f.read()
    
    # 验证PCM数据长度是否为偶数（16位PCM要求）
    if len(pcm_data) % 2 != 0:
        print(f"[WARNING] PCM数据长度不是偶数: {len(pcm_data)}字节，可能格式不正确")
        # 如果数据长度不是偶数，可能需要调整或报错
        # 这里我们尝试修复：如果是单字节问题，可以丢弃最后一个字节
        pcm_data = pcm_data[:len(pcm_data) - 1]
    
    # 创建WAV文件
    with wave.open(wav_file, 'wb') as f:
        f.setnchannels(1)  # 单声道
        f.setsampwidth(2)  # 16位
        f.setframerate(sample_rate)  # 采样率
        f.writeframes(pcm_data)
    
    # 验证生成的WAV文件
    try:
        with wave.open(wav_file, 'rb') as test_f:
            frames = test_f.getnframes()
            print(f"[语音合成] WAV文件验证: {frames}帧, 采样率: {test_f.getframerate()}Hz")
    except Exception as e:
        print(f"[语音合成] WAV文件验证失败: {e}")
    
    return wav_file


def get_credentials(service_type):
    """获取API凭证"""
    credentials = get_api_credentials('tts')
    return {
        'appid': credentials.get('appid') or os.environ.get('TTS_APPID', ''),
        'api_key': credentials.get('key') or os.environ.get('TTS_KEY', ''),
        'api_secret': credentials.get('secret') or os.environ.get('TTS_SECRET', ''),
        'appid_configured': bool(credentials.get('appid') or os.environ.get('TTS_APPID')),
        'api_key_configured': bool(credentials.get('key') or os.environ.get('TTS_KEY')),
        'api_secret_configured': bool(credentials.get('secret') or os.environ.get('TTS_SECRET'))
    }


@synthesis_bp.route('/api/languages', methods=['GET'])
@synthesis_bp.route('/api/synthesis/languages', methods=['GET'])
def get_languages():
    """获取支持的语言列表"""
    return jsonify({
        'languages': [
            {
                'code': code,
                'name': name,
                'speaker_count': sum(
                    1 for speaker in TTS_SPEAKERS.values()
                    if speaker['language'] == code
                )
            }
            for code, name in TTS_LANGUAGES.items()
        ]
    })


@synthesis_bp.route('/api/speakers', methods=['GET'])
@synthesis_bp.route('/api/synthesis/speakers', methods=['GET'])
def get_speakers():
    """获取支持的发音人列表"""
    language = request.args.get('language', 'zh')
    
    # 将简短语言代码映射到完整语言代码
    language_mapping = {
        'zh': 'zh-cn',
        'en': 'en-us',
        'ja': 'ja-jp',
        'ko': 'ko-kr',
        'fr': 'fr-fr',
        'de': 'de-de',
        'es': 'es-es',
        'ru': 'ru-ru',
        'it': 'it-it',
        'pt': 'pt-pt',
        'ar': 'ar-eg'
    }
    
    # 获取完整语言代码
    full_language = language_mapping.get(language, language)
    
    # 如果传入的是完整语言代码，也尝试匹配
    if '-' in language and language not in language_mapping.values():
        # 提取语言前缀（如zh-CN中的zh）
        lang_prefix = language.split('-')[0].lower()
        if lang_prefix in language_mapping:
            full_language = language_mapping[lang_prefix]
    
    speakers = []
    for speaker_id, speaker_info in TTS_SPEAKERS.items():
        if speaker_info['language'] == full_language:
            speakers.append({
                'id': speaker_id,
                'name': speaker_info['name'],
                'code': speaker_info['code'],
                'function': speaker_info.get('function', ''),
                'language': speaker_info['language'],
                'language_name': speaker_info.get('language_name', ''),
                'gender': speaker_info.get('gender', ''),
                'gender_group': speaker_info.get('gender_group', 'other'),
                'desc': speaker_info.get('desc', ''),
                'style': speaker_info.get('style', '')
            })
    
    # 确保返回的JSON格式正确，避免重复的大括号和数据
    response = {'speakers': speakers}
    return jsonify(response)


@synthesis_bp.route('/api/synthesize', methods=['POST'])
def synthesize():
    """处理语音合成请求"""
    try:
        # 获取请求参数
        data = request.json
        
        # 从环境变量补充缺失的凭证
        env_credentials = get_credentials('synthesize')
        print(env_credentials)
        data['appid'] = data.get('appid') or env_credentials.get('appid', '')
        data['apikey'] = data.get('api_key') or env_credentials.get('api_key', '')
        data['apisecret'] = data.get('api_secret') or env_credentials.get('api_secret', '')
        print(data)
        
        # 验证必要参数
        required_params = ['appid', 'apikey', 'apisecret', 'text']
        for param in required_params:
            if param not in data or not data[param]:
                return jsonify({'error': f'缺少必要参数: {param}'}), 400
        
        # 获取发音人的实际code
        speaker_id = data.get('speaker', 'zh-cn-woman-1')
        if speaker_id in TTS_SPEAKERS:
            data['vcn'] = TTS_SPEAKERS[speaker_id]['code']
        else:
            # 直接使用传入的speaker_id作为vcn值，不进行校验
            data['vcn'] = speaker_id
        
        # 调用合成函数
        audio_file_path, error = synthesize_speech(data)
        
        if error:
            # 检查error是否为JSON格式的字符串（特别是错误码11200的情况）
            try:
                error_data = json.loads(error)
                if isinstance(error_data, dict) and 'code' in error_data:
                    # 如果是包含code的字典，直接返回解析后的数据
                    return jsonify({
                        'success': False,
                        'error': error_data  # 直接返回包含code的错误对象
                    }), 400
            except (json.JSONDecodeError, TypeError):
                # 如果不是JSON格式，按原来的方式处理
                pass
            
            return jsonify({'error': error}), 500
            
        if not audio_file_path:
            return jsonify({'error': '语音合成失败'}), 500
        
        # 根据aue参数处理不同格式
        aue = data.get('aue', 'raw')
        sample_rate = 16000
        if 'auf' in data:
            rate_match = data['auf'].lower().find('rate=')
            if rate_match != -1:
                try:
                    rate_str = data['auf'][rate_match+5:].split(';')[0].strip()
                    sample_rate = int(rate_str)
                except:
                    pass
        
        # 如果是PCM格式，转换为WAV
        if aue == 'raw':
            wav_file = pcm_to_wav(audio_file_path, sample_rate)
            mime_type = 'audio/wav'
            file_ext = '.wav'
        elif aue == 'lame':
            wav_file = audio_file_path
            mime_type = 'audio/mp3'
            file_ext = '.mp3'
        else:  # 其他格式
            wav_file = audio_file_path
            mime_type = 'audio/wav'  # 默认使用wav
            file_ext = '.wav'
        
        # 生成唯一的文件名
        filename = f"synthesized_{uuid.uuid4().hex}{file_ext}"
        
        # 读取音频文件内容到内存，然后删除临时文件
        try:
            with open(wav_file, 'rb') as f:
                audio_content = f.read()
            
            # 立即清理临时文件
            if audio_file_path and os.path.exists(audio_file_path):
                try:
                    os.remove(audio_file_path)
                except:
                    pass
            if wav_file and os.path.exists(wav_file) and wav_file != audio_file_path:
                try:
                    os.remove(wav_file)
                except:
                    pass
            
            # 使用BytesIO返回音频内容
            from io import BytesIO
            audio_io = BytesIO(audio_content)
            audio_io.seek(0)
            
            return send_file(
                audio_io,
                mimetype=mime_type,
                as_attachment=True,
                download_name=filename
            )
            
        except Exception as file_error:
            print(f"读取音频文件错误: {file_error}")
            return jsonify({'error': f'读取音频文件失败: {file_error}'}), 500
        
    except Exception as e:
        print(f"合成处理错误: {e}")
        # 确保在异常情况下也清理临时文件
        if 'audio_file_path' in locals() and audio_file_path and os.path.exists(audio_file_path):
            try:
                os.remove(audio_file_path)
            except:
                pass
        if 'wav_file' in locals() and wav_file and os.path.exists(wav_file) and wav_file != audio_file_path:
            try:
                os.remove(wav_file)
            except:
                pass
        return jsonify({'error': str(e)}), 500
