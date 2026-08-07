#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
超拟人合成模块
提供超拟人语音合成功能的API类和路由
"""

import _thread as thread
import base64
import hashlib
import hmac
import json
import logging
import os
import ssl
import tempfile
import time
import uuid
import wave
from datetime import datetime
from time import mktime
from urllib.parse import urlencode
from wsgiref.handlers import format_date_time

import websocket
from config import get_api_credentials, get_service_url
from dotenv import load_dotenv
from flask import Blueprint, jsonify, render_template, request

# 加载环境变量
load_dotenv()

# 创建蓝图
super_smart_tts_bp = Blueprint('super_smart_tts', __name__)

# 发音人列表 - 根据文档和示例更新
SUPER_SMART_TTS_SPEAKERS = {
    # x6 系列 (超拟人)
    'x6_lingfeibo_pro': {'name': '聆飞博-超拟人', 'code': 'x6_lingfeibo_pro', 'language': 'zh-cn', 'gender': '男声', 'style': '超拟人'},
    'x6_lingxiaolu_pro': {'name': '聆小璐-超拟人', 'code': 'x6_lingxiaolu_pro', 'language': 'zh-cn', 'gender': '女声', 'style': '超拟人'},
    'x6_lingfeiyi_pro': {'name': '聆飞逸-超拟人', 'code': 'x6_lingfeiyi_pro', 'language': 'zh-cn', 'gender': '男声', 'style': '超拟人'},
    
    # x4 系列 (支持 oral 参数)
    'x4_lingxiaoxuan_oral': {'name': '聆小璇 (Oral)', 'code': 'x4_lingxiaoxuan_oral', 'language': 'zh-cn', 'gender': '女声', 'style': '通用'},
    'x4_lingfeizhe_oral': {'name': '聆飞哲 (Oral)', 'code': 'x4_lingfeizhe_oral', 'language': 'zh-cn', 'gender': '男声', 'style': '通用'},
    'x4_lingfeiyi_oral': {'name': '聆飞逸 (Oral)', 'code': 'x4_lingfeiyi_oral', 'language': 'zh-cn', 'gender': '男声', 'style': '通用'},
    'x4_lingyuzhao_oral': {'name': '聆玉昭 (Oral)', 'code': 'x4_lingyuzhao_oral', 'language': 'zh-cn', 'gender': '女声', 'style': '通用'},
    'x4_lingxiaoyue_oral': {'name': '聆小悦 (Oral)', 'code': 'x4_lingxiaoyue_oral', 'language': 'zh-cn', 'gender': '女声', 'style': '通用'},
    'x4_lingxiaoqi_oral': {'name': '聆小琪 (Oral)', 'code': 'x4_lingxiaoqi_oral', 'language': 'zh-cn', 'gender': '女声', 'style': '通用'},
    'x4_lingyuyan_oral': {'name': '聆语嫣 (Oral)', 'code': 'x4_lingyuyan_oral', 'language': 'zh-cn', 'gender': '女声', 'style': '通用'},
    'x4_oppo_oral': {'name': '特定发音人 (Oppo)', 'code': 'x4_oppo_oral', 'language': 'zh-cn', 'gender': '特定', 'style': '特定音色'},
}

class Ws_Param(object):
    # 初始化
    def __init__(self, APPID, APIKey, APISecret, Text, VCN="x6_lingfeibo_pro", 
                 Speed=50, Volume=50, Pitch=50,
                 Rhy=0, Bgs=0, Reg=0, Rdn=0,
                 Encoding="lame", SampleRate=24000):
        self.APPID = APPID
        self.APIKey = APIKey
        self.APISecret = APISecret
        self.Text = Text
        self.VCN = VCN
        self.Speed = Speed
        self.Volume = Volume
        self.Pitch = Pitch
        self.Rhy = Rhy
        self.Bgs = Bgs
        self.Reg = Reg
        self.Rdn = Rdn
        self.Encoding = Encoding
        self.SampleRate = SampleRate

        # 公共参数(common)
        self.CommonArgs = {"app_id": self.APPID, "status": 2}
        
        # 业务参数(business)
        self.BusinessArgs = {
            "tts": {
                "vcn": self.VCN,
                "volume": self.Volume,
                "rhy": self.Rhy,   # 是否返回拼音标注
                "speed": self.Speed,
                "pitch": self.Pitch,
                "bgs": self.Bgs,   # 背景音
                "reg": self.Reg,   # 英文发音方式
                "rdn": self.Rdn,   # 数字发音方式
                "audio": {
                    "encoding": self.Encoding,  # 合成音频格式，lame为mp3
                    "sample_rate": self.SampleRate,
                    "channels": 1,
                    "bit_depth": 16,
                    "frame_size": 0
                }
            }
        }
        
        # 针对 x4 系列发音人添加 oral 参数
        if self.VCN.startswith('x4_'):
            self.BusinessArgs['oral'] = {
                "oral_level": "mid"
            }

        self.Data = {
            "text": {
                "encoding": "utf8",
                "compress": "raw",
                "format": "plain",
                "status": 2,
                "seq": 0,
                "text": str(base64.b64encode(self.Text.encode('utf-8')), "UTF8")
            }
        }

    # 生成url
    def create_url(self, req_url):
        url_parts = req_url.split("://")
        if len(url_parts) < 2:
            raise ValueError("Invalid URL format")
        
        schema = url_parts[0]
        host_path = url_parts[1]
        
        host_parts = host_path.split("/", 1)
        host = host_parts[0]
        path = "/" + host_parts[1] if len(host_parts) > 1 else "/"
        
        now = datetime.now()
        date = format_date_time(mktime(now.timetuple()))
        
        signature_origin = "host: {}\ndate: {}\nGET {} HTTP/1.1".format(host, date, path)
        
        signature_sha = hmac.new(self.APISecret.encode('utf-8'), signature_origin.encode('utf-8'),
                                 digestmod=hashlib.sha256).digest()
        signature_sha = base64.b64encode(signature_sha).decode(encoding='utf-8')
        
        authorization_origin = "api_key=\"%s\", algorithm=\"%s\", headers=\"%s\", signature=\"%s\"" % (
            self.APIKey, "hmac-sha256", "host date request-line", signature_sha)
        authorization = base64.b64encode(authorization_origin.encode('utf-8')).decode(encoding='utf-8')
        
        values = {
            "host": host,
            "date": date,
            "authorization": authorization
        }
        
        return req_url + "?" + urlencode(values)

def synthesize_super_smart_speech(data):
    """调用超拟人合成API"""
    try:
        # 创建临时文件路径 (MP3格式)
        temp_fd, audio_file_path = tempfile.mkstemp(suffix='.mp3', prefix='sstts_')
        os.close(temp_fd)
        print(f"[超拟人合成] 创建临时文件: {audio_file_path}")
        
        # 获取凭证
        appid = data.get('appid')
        apikey = data.get('apikey')
        apisecret = data.get('apisecret')
        text = data.get('text')
        
        # 获取参数
        vcn = data.get('vcn', 'x6_lingfeibo_pro')
        speed = int(data.get('speed', 50))
        volume = int(data.get('volume', 50))
        pitch = int(data.get('pitch', 50))
        rhy = int(data.get('rhy', 0))
        bgs = int(data.get('bgs', 0))
        reg = int(data.get('reg', 0))
        rdn = int(data.get('rdn', 0))
        encoding = data.get('audio_encoding', 'lame')
        sample_rate = int(data.get('sample_rate', 24000))
        
        # 创建合成参数对象
        wsParam = Ws_Param(APPID=appid, APIKey=apikey, APISecret=apisecret, Text=text, 
                           VCN=vcn, Speed=speed, Volume=volume, Pitch=pitch,
                           Rhy=rhy, Bgs=bgs, Reg=reg, Rdn=rdn,
                           Encoding=encoding, SampleRate=sample_rate)
        
        # 默认请求URL
        # 更新为官方文档推荐的 URL (使用 mcd9m97e6 以支持 x6 系列发音人)
        req_url = 'wss://cbm01.cn-huabei-1.xf-yun.com/v1/private/mcd9m97e6'
        
        audio_data = bytearray()
        error_info = None
        connection_closed = False
        
        def on_message(ws, message):
            nonlocal audio_data, error_info, connection_closed
            try:
                message_json = json.loads(message)
                code = message_json["header"]["code"]
                sid = message_json["header"]["sid"]
                
                if "payload" in message_json:
                    if "audio" in message_json["payload"]:
                        audio_blob = message_json["payload"]["audio"]['audio']
                        audio_binary = base64.b64decode(audio_blob)
                        status = message_json["payload"]['audio']["status"]
                        
                        audio_data.extend(audio_binary)
                        
                        if status == 2:
                            print("ws is closed")
                            ws.close()
                            connection_closed = True
                    elif "result_semantic" in message_json["payload"]:
                        # 处理语义结果，目前仅打印日志
                        print("Received result_semantic:", message_json["payload"]["result_semantic"])
                        # 检查header中的status，如果是2则关闭
                        if message_json["header"]["status"] == 2:
                             print("ws is closed (by header status)")
                             ws.close()
                             connection_closed = True

                
                if code != 0:
                    errMsg = message_json["header"]["message"]
                    print("sid:%s call error:%s code is:%s" % (sid, errMsg, code))
                    error_info = f"调用失败: {errMsg} (code: {code})"
                    connection_closed = True
                    ws.close()

            except Exception as e:
                print("receive msg,but parse exception:", e)
                print("raw message:", message)
                error_info = f"解析消息异常: {str(e)}"
                connection_closed = True
                ws.close()

        def on_error(ws, error):
            nonlocal error_info
            print("### error:", error)
            error_info = f"WebSocket错误: {str(error)}"

        def on_close(ws, *args):
            nonlocal connection_closed
            print("### closed ###")
            connection_closed = True

        def on_open(ws):
            def run(*args):
                d = {
                    "header": wsParam.CommonArgs,
                    "parameter": wsParam.BusinessArgs,
                    "payload": wsParam.Data,
                }
                d_json = json.dumps(d)
                print("------>开始发送文本数据")
                print(f"请求参数: {d_json}")
                ws.send(d_json)
            
            thread.start_new_thread(run, ())

        websocket.enableTrace(False)
        wsUrl = wsParam.create_url(req_url)
        print(f"鉴权URL: {wsUrl}")
        print(f"AppID: {wsParam.APPID}")
        print(f"APIKey: {wsParam.APIKey[:4]}...{wsParam.APIKey[-4:] if len(wsParam.APIKey) > 8 else ''}")
        print(f"APISecret: {wsParam.APISecret[:4]}...{wsParam.APISecret[-4:] if len(wsParam.APISecret) > 8 else ''}")
        ws = websocket.WebSocketApp(wsUrl, on_message=on_message, on_error=on_error, on_close=on_close)
        ws.on_open = on_open
        
        # 启动WebSocket连接
        import threading
        ws_thread = threading.Thread(target=ws.run_forever, kwargs={"sslopt": {"cert_reqs": ssl.CERT_NONE}})
        ws_thread.daemon = True
        ws_thread.start()
        
        # 等待完成
        timeout = 60
        start_time = time.time()
        while not connection_closed and time.time() - start_time < timeout:
            time.sleep(0.1)
            
        if not connection_closed:
            ws.close()
            return None, "合成超时"
            
        if error_info:
            return None, error_info
            
        if len(audio_data) > 0:
            with open(audio_file_path, 'wb') as f:
                f.write(audio_data)
            return audio_file_path, None
        else:
            return None, "未接收到音频数据"
            
    except Exception as e:
        return None, f"处理异常: {str(e)}"

@super_smart_tts_bp.route('/api/super_smart_tts/speakers', methods=['GET'])
def get_speakers():
    """
    Get list of available speakers for Super Smart TTS.
    Returns a list of dictionaries with 'vcn', 'name', and 'description'.
    """
    speakers_list = []
    for code, info in SUPER_SMART_TTS_SPEAKERS.items():
        speakers_list.append({
            "vcn": code,
            "name": info['name'],
            "description": f"{info['gender']}, {info['style']}"
        })
    return jsonify(speakers_list)

@super_smart_tts_bp.route('/api/super_smart_tts/synthesize', methods=['POST'])
def synthesize():
    """处理超拟人合成请求"""
    try:
        data = request.json
        
        # 获取凭证 (优先使用前端传来的，其次是环境变量)
        # 尝试获取TTS凭证
        env_credentials = get_api_credentials('tts') or {}
        # 尝试获取Spark凭证
        spark_credentials = get_api_credentials('spark') or {}
        
        if not data.get('appid'):
            data['appid'] = env_credentials.get('appid') or spark_credentials.get('app_id')
        if not data.get('apikey'):
            data['apikey'] = env_credentials.get('key') or spark_credentials.get('api_key')
        if not data.get('apisecret'):
            data['apisecret'] = env_credentials.get('secret') or spark_credentials.get('api_secret')
            
        # 验证必要参数
        required_params = ['appid', 'apikey', 'apisecret', 'text']
        for param in required_params:
            if param not in data or not data[param]:
                return jsonify({'error': f'缺少必要参数: {param}'}), 400
                
        # 调用合成
        audio_file_path, error = synthesize_super_smart_speech(data)
        
        if error:
            return jsonify({'error': error}), 500
            
        # 读取文件并返回
        try:
            with open(audio_file_path, 'rb') as f:
                audio_content = f.read()
                
            # 清理临时文件
            os.remove(audio_file_path)
            
            from io import BytesIO
            return send_file(
                BytesIO(audio_content),
                mimetype='audio/mp3',
                as_attachment=False,
                download_name=f'super_smart_tts_{uuid.uuid4().hex}.mp3'
            )
        except Exception as e:
            return jsonify({'error': f'读取音频文件失败: {str(e)}'}), 500
            
    except Exception as e:
        return jsonify({'error': str(e)}), 500

from flask import send_file
