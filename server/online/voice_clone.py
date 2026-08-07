# -*- coding: utf-8 -*-

"""
一句话复刻（多风格版）模块
提供声音复刻训练和合成功能的API
"""

import base64
import hashlib
import hmac
import json
import os
import ssl
import tempfile
import time
import uuid
from datetime import datetime
from time import mktime
from urllib.parse import urlencode, urlparse
from wsgiref.handlers import format_date_time

import requests
import websocket
from audio_converter import AudioConverter
from flask import (Blueprint, after_this_request, current_app, jsonify,
                   render_template, request, send_file)


# 加载 .env 文件
def load_env_file():
    # 当前文件: server/online/voice_clone.py
    # 目标: speech_service/.env
    # 1. server/online
    # 2. server
    # 3. speech_service
    env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), '.env')
    if os.path.exists(env_path):
        with open(env_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                if '=' in line:
                    key, value = line.split('=', 1)
                    key = key.strip()
                    value = value.strip()
                    if key and value:
                        os.environ[key] = value

load_env_file()

# 创建蓝图
voice_clone_bp = Blueprint('voice_clone', __name__)

def get_credentials(data):
    """获取鉴权信息，优先使用请求参数，其次使用环境变量。"""
    appid = data.get('appid')
    apikey = data.get('apikey')
    apisecret = data.get('apisecret')

    if not appid:
        appid = os.environ.get('VC_APPID') or os.environ.get('TTS_APPID')
    if not apikey:
        apikey = os.environ.get('VC_API_KEY') or os.environ.get('VC_APIKEY') or os.environ.get('TTS_KEY')
    if not apisecret:
        apisecret = os.environ.get('VC_API_SECRET') or os.environ.get('VC_APISECRET') or os.environ.get('TTS_SECRET')
        
    return appid, apikey, apisecret

class VoiceCloneApi:
    """声音复刻API封装"""
    
    TOKEN_URL = "http://avatar-hci.xfyousheng.com/aiauth/v1/token"
    TRAIN_BASE_URL = "http://opentrain.xfyousheng.com/voice_train"
    
    def __init__(self, appid, apikey, apisecret=None):
        self.appid = appid
        self.apikey = apikey
        self.apisecret = apisecret
        self.token = None
        self.token_expire_time = 0

    def _get_token(self):
        """获取鉴权token"""
        # 如果token存在且未过期（提前60秒刷新），直接返回
        if self.token and time.time() < self.token_expire_time - 60:
            return self.token
            
        timestamp = int(time.time() * 1000)
        body = {
            "base": {
                "appid": self.appid,
                "version": "v1",
                "timestamp": str(timestamp)
            },
            "model": "remote"
        }
        
        # 计算Authorization
        body_str = json.dumps(body)
        key_sign = hashlib.md5((self.apikey + str(timestamp)).encode('utf-8')).hexdigest()
        sign = hashlib.md5((key_sign + body_str).encode("utf-8")).hexdigest()
        
        headers = {
            "Authorization": sign,
            "Content-Type": "application/json"
        }
        
        try:
            response = requests.post(self.TOKEN_URL, data=body_str, headers=headers)
            resp_data = response.json()
            
            if resp_data.get('retcode') == '000000':
                self.token = resp_data['accesstoken']
                # expiresin是秒数，默认7200
                expires_in = int(resp_data.get('expiresin', 7200))
                self.token_expire_time = time.time() + expires_in
                return self.token
            else:
                raise Exception(f"获取Token失败: {resp_data.get('retcode')} - {resp_data.get('retmsg')}")
        except Exception as e:
            print(f"[VoiceClone] 获取Token异常: {e}")
            raise

    def _get_header(self, body):
        """生成业务接口请求头"""
        timestamp = int(time.time() * 1000)
        token = self._get_token()
        
        # 计算签名
        # 注意：这里参考train.py的逻辑，虽然使用str(body)在字典情况下可能不标准（单引号），
        # 但为了保持一致性，我们尝试模拟train.py的行为。
        # 如果body是bytes（multipart），直接使用。
        # 如果body是dict，转为字符串。
        
        if isinstance(body, dict):
            # train.py中使用的是 str(body)，这会产生 {'key': 'value'} 格式的字符串
            content_to_sign = str(body)
        elif isinstance(body, bytes):
            # 如果是bytes，我们假设直接签名字节内容
            # 但train.py中 MultipartEncoder 的 str() 行为不明确
            # 这里我们尝试直接签名字节内容
            content_to_sign = body
            # 如果body是bytes，需要处理一下类型兼容，因为下面的hashlib需要bytes
            pass
        else:
            content_to_sign = str(body)

        if isinstance(content_to_sign, str):
            content_to_sign_bytes = content_to_sign.encode('utf-8')
        else:
            content_to_sign_bytes = content_to_sign

        key_sign = hashlib.md5(content_to_sign_bytes).hexdigest()
        sign = hashlib.md5((self.apikey + str(timestamp) + key_sign).encode("utf-8")).hexdigest()
        
        return {
            "X-Sign": sign,
            "X-Token": token,
            "X-AppId": self.appid,
            "X-Time": str(timestamp)
        }

    def get_train_text(self):
        """获取训练文本"""
        text_id = 5001  # 通用训练文本集
        body = {"textId": text_id}
        headers = self._get_header(body)
        
        url = f"{self.TRAIN_BASE_URL}/task/traintext"
        response = requests.post(url, json=body, headers=headers)
        return response.json()

    def create_task(self, task_name="VoiceCloneTask", resource_name="MyVoice"):
        """创建训练任务"""
        # 注意：这里必须和train.py保持一致，engineVersion为omni_v1
        body = {
            "engineVersion": "omni_v1",
            "taskName": task_name,
            "sex": 1,  # 默认男，实际应该让用户选，这里简化
            "resourceType": 12,
            "resourceName": resource_name,
            "language": "cn"
        }
        
        headers = self._get_header(body)
        url = f"{self.TRAIN_BASE_URL}/task/add"
        
        response = requests.post(url, json=body, headers=headers)
        return response.json()

    def add_audio(self, task_id, audio_file_path, text_id, text_seg_id):
        """添加音频（上传文件）"""
        url = f"{self.TRAIN_BASE_URL}/audio/v1/add"
        # 注意：API文档和train.py在上传文件时有出入
        # train.py中addAudio是传url，addAudiofromPC是传文件
        # addAudiofromPC使用的url是 /task/submitWithAudio 还是 /audio/v1/add ?
        # train.py line 106: url = 'http://opentrain.xfyousheng.com/voice_train/task/submitWithAudio'
        # 但方法名是 addAudiofromPC。
        # 如果我们要分步（先创建任务，再加音频，再提交），应该用 /audio/v1/add 配合文件上传？
        # 接口文档显示 /audio/v1/add 参数 body 中有 audioUrl。
        # 如果要传文件，可能需要用 object storage 或者 submitWithAudio 接口（一次性提交？）。
        # train.py中 addAudiofromPC 使用 submitWithAudio 接口，它似乎是把 创建任务+添加音频+提交 合并了？
        # 不，train.py line 107 调用了 createTask()，得到 taskId。
        # 然后 submitWithAudio 接收 taskId。
        
        # 我们采用 train.py 中的 addAudiofromPC 的逻辑，使用 submitWithAudio 接口
        # 但这个接口名字叫 submitWithAudio，是否意味着它也同时执行了 submit 操作？
        # train.py 中 addAudiofromPC 后，main 函数里还调用了 submitTask()。
        # 如果 submitWithAudio 已经提交了，再 submitTask 可能会报错或者被忽略。
        # 让我们检查 train.py。
        # line 166 calling addAudiofromPC
        # line 169 calling submitTask
        # 这意味着 submitWithAudio 只是 "submit audio to task"，而不是 "submit task to train"。
        
        submit_url = f"{self.TRAIN_BASE_URL}/task/submitWithAudio"
        
        # 构造 multipart/form-data
        # 使用 requests 的 PreparedRequest 来处理
        with open(audio_file_path, 'rb') as f:
            files = {
                'file': ('audio.wav', f, 'audio/wav')
            }
            data = {
                'taskId': str(task_id),
                'textId': str(text_id),
                'textSegId': str(text_seg_id)
            }
            
            # 创建 Request 对象
            req = requests.Request('POST', submit_url, files=files, data=data)
            prepped = req.prepare()
            
            # 计算签名
            auth_headers = self._get_header(prepped.body)
            
            # 更新请求头
            prepped.headers.update(auth_headers)
            
            # 发送请求
            response = requests.Session().send(prepped)
            return response.json()

    def submit_task(self, task_id):
        """提交训练任务"""
        body = {"taskId": task_id}
        headers = self._get_header(body)
        url = f"{self.TRAIN_BASE_URL}/task/submit"
        response = requests.post(url, json=body, headers=headers)
        return response.json()

    def get_task_result(self, task_id):
        """查询任务结果"""
        body = {"taskId": task_id}
        headers = self._get_header(body)
        url = f"{self.TRAIN_BASE_URL}/task/result"
        response = requests.post(url, json=body, headers=headers)
        return response.json()


# 路由定义

@voice_clone_bp.route('/voice_clone')
def index():
    """渲染一句话复刻页面"""
    # 从环境变量读取默认配置
    default_appid = os.getenv('VOICE_CLONE_APPID', '')
    default_apikey = os.getenv('VOICE_CLONE_KEY', '')
    default_apisecret = os.getenv('VOICE_CLONE_SECRET_KEY', '')

    from config import ui_config
    return render_template('online/voice_clone.html',
                         default_appid=default_appid,
                         default_apikey=default_apikey,
                         default_apisecret=default_apisecret,
                         show_global_api_config=ui_config.SHOW_GLOBAL_API_CONFIG)

@voice_clone_bp.route('/api/voice_clone/train_text', methods=['POST'])
def get_train_text():
    data = request.json or {}
    appid, apikey, _ = get_credentials(data)
    
    # 优先尝试从本地文件读取 (不需要鉴权)
    try:
        import ast

        # 使用相对路径: 当前文件所在目录下的 config/segtxt.json
        current_dir = os.path.dirname(os.path.abspath(__file__))
        file_path = os.path.join(current_dir, 'config', 'segtxt.json')
        # print(f"[VoiceClone] Trying to read local text from: {file_path}")
        
        if os.path.exists(file_path):
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                    # print(f"[VoiceClone] File content length: {len(content)}")
                    # 尝试解析
                    try:
                        file_data = ast.literal_eval(content)
                        # print("[VoiceClone] ast.literal_eval success")
                    except Exception as parse_err:
                        # print(f"[VoiceClone] ast.literal_eval failed: {parse_err}. Trying json.loads")
                        import json
                        file_data = json.loads(content)
                        
                    if isinstance(file_data, dict) and 'data' in file_data:
                        # print("[VoiceClone] Data format valid, returning local data")
                        # 构造前端期望的格式
                        return jsonify({
                            'code': '000000',
                            'message': 'success',
                            'data': file_data['data']
                        })
                    else:
                         print(f"[VoiceClone] Invalid data structure: {file_data.keys() if isinstance(file_data, dict) else type(file_data)}")
            except Exception as e:
                print(f"[VoiceClone] Error reading/parsing local file: {e}")
                # 读取失败则继续走API
        else:
            print("[VoiceClone] Local file not found")
    except Exception as e:
        print(f"[VoiceClone] Local file check error: {e}")

    # 如果本地读取失败，则检查鉴权并走API
    if not appid or not apikey:
        return jsonify({'code': -1, 'message': 'Missing appid or apikey, and local file not found/valid'}), 400
        
    try:
        api = VoiceCloneApi(appid, apikey)
        result = api.get_train_text()
        return jsonify(result)
    except Exception as e:
        return jsonify({'code': -1, 'message': str(e)}), 500

@voice_clone_bp.route('/api/voice_clone/create_task', methods=['POST'])
def create_task():
    data = request.json or {}
    appid, apikey, _ = get_credentials(data)
    task_name = data.get('task_name', 'DefaultTask')
    resource_name = data.get('resource_name', 'DefaultVoice')
    
    if not appid or not apikey:
        return jsonify({'code': -1, 'message': 'Missing appid or apikey'}), 400
        
    try:
        api = VoiceCloneApi(appid, apikey)
        result = api.create_task(task_name, resource_name)
        return jsonify(result)
    except Exception as e:
        return jsonify({'code': -1, 'message': str(e)}), 500

@voice_clone_bp.route('/api/voice_clone/upload_audio', methods=['POST'])
def upload_audio():
    # 处理文件上传
    if 'file' not in request.files:
        return jsonify({'code': -1, 'message': 'No file part'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'code': -1, 'message': 'No selected file'}), 400
        
    appid, apikey, _ = get_credentials(request.form)
    task_id = request.form.get('task_id')
    text_id = request.form.get('text_id')
    text_seg_id = request.form.get('text_seg_id')
    
    if not all([appid, apikey, task_id, text_id, text_seg_id]):
        return jsonify({'code': -1, 'message': 'Missing parameters'}), 400
        
    temp_path = None
    wav_path = None
    try:
        # 获取原始文件扩展名
        _, ext = os.path.splitext(file.filename)
        if not ext:
            ext = '.wav' # 默认
            
        # 保存临时文件
        temp_fd, temp_path = tempfile.mkstemp(suffix=ext)
        os.close(temp_fd)
        file.save(temp_path)
        
        # 转换为WAV
        wav_path, error = AudioConverter.convert_to_wav(temp_path)
        if error:
            raise Exception(f"Audio conversion failed: {error}")
            
        api = VoiceCloneApi(appid, apikey)
        result = api.add_audio(task_id, wav_path, text_id, text_seg_id)
        
        # 清理
        if os.path.exists(temp_path):
            os.remove(temp_path)
        if wav_path != temp_path and os.path.exists(wav_path):
            os.remove(wav_path)
        
        return jsonify(result)
    except Exception as e:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)
        if wav_path and wav_path != temp_path and os.path.exists(wav_path):
            os.remove(wav_path)
        return jsonify({'code': -1, 'message': str(e)}), 500

@voice_clone_bp.route('/api/voice_clone/submit_task', methods=['POST'])
def submit_task():
    data = request.json or {}
    appid, apikey, _ = get_credentials(data)
    task_id = data.get('task_id')
    
    if not all([appid, apikey, task_id]):
        return jsonify({'code': -1, 'message': 'Missing parameters'}), 400
        
    try:
        api = VoiceCloneApi(appid, apikey)
        result = api.submit_task(task_id)
        return jsonify(result)
    except Exception as e:
        return jsonify({'code': -1, 'message': str(e)}), 500

@voice_clone_bp.route('/api/voice_clone/status', methods=['POST'])
def check_status():
    data = request.json or {}
    appid, apikey, _ = get_credentials(data)
    task_id = data.get('task_id')
    
    if not all([appid, apikey, task_id]):
        return jsonify({'code': -1, 'message': 'Missing parameters'}), 400
        
    try:
        api = VoiceCloneApi(appid, apikey)
        result = api.get_task_result(task_id)
        return jsonify(result)
    except Exception as e:
        return jsonify({'code': -1, 'message': str(e)}), 500

class Ws_Param(object):
    # 初始化
    def __init__(self, APPID, APIKey, APISecret, Text, ResId):
        self.APPID = APPID
        self.APIKey = APIKey
        self.APISecret = APISecret
        self.Text = Text
        self.ResId = ResId

        # 公共参数(common)
        # 在这里通过res_id 来设置通过哪个音库合成
        self.CommonArgs = {"app_id": self.APPID, "res_id": self.ResId, "status": 2}
        # 业务参数(business)，更多个性化参数可在官网查看
        self.BusinessArgs = {
            "tts": {
                "rhy": 0,
                "vcn": "x6_clone",  # 固定值，多风格版需要传x6_clone
                "volume": 50,    # 设置音量大小
                "pybuffer": 1,
                "speed": 50,    # 设置合成语速，值越大，语速越快
                "pitch": 50,    # 设置振幅高低，可通过该参数调整效果
                "bgs": 0,
                "reg": 0,
                "rdn": 0,
                "audio": {
                    "encoding": "lame",  # 合成音频格式
                    "sample_rate": 16000,  # 合成音频采样率
                    "channels": 1,
                    "bit_depth": 16,
                    "frame_size": 0
                },
                "pybuf": {
                    "encoding": "utf8",
                    "compress": "raw",
                    "format": "plain"
                }
            }
        }
        self.Data = {
            "text": {
                "encoding": "utf8",
                "compress": "raw",
                "format": "plain",
                "status": 2,
                "seq": 0,
                "text": str(base64.b64encode(self.Text.encode('utf-8')), "utf-8")   # 待合成文本base64格式
            }
        }

@voice_clone_bp.route('/api/voice_clone/synthesis', methods=['POST'])
def synthesis():
    data = request.json or {}
    appid, apikey, apisecret = get_credentials(data)
    res_id = data.get('res_id')
    text = data.get('text')
    
    if not all([appid, apikey, apisecret, res_id, text]):
        return jsonify({'code': -1, 'message': 'Missing parameters'}), 400
        
    res_id = res_id.strip()
    print(f"[Synthesis] Params: res_id={res_id}, text_len={len(text)}, text_preview={text[:20]}")
        
    # 鉴权URL
    def assemble_ws_auth_url(requset_url, method="GET", api_key="", api_secret=""):
        u = urlparse(requset_url)
        host = u.hostname
        path = u.path
        now = datetime.now()
        date = format_date_time(mktime(now.timetuple()))
        signature_origin = "host: {}\ndate: {}\n{} {} HTTP/1.1".format(host, date, method, path)
        signature_sha = hmac.new(api_secret.encode('utf-8'), signature_origin.encode('utf-8'),
                                 digestmod=hashlib.sha256).digest()
        signature_sha = base64.b64encode(signature_sha).decode(encoding='utf-8')
        authorization_origin = "api_key=\"%s\", algorithm=\"%s\", headers=\"%s\", signature=\"%s\"" % (
            api_key, "hmac-sha256", "host date request-line", signature_sha)
        authorization = base64.b64encode(authorization_origin.encode('utf-8')).decode(encoding='utf-8')
        values = {
            "host": host,
            "date": date,
            "authorization": authorization
        }
        return requset_url + "?" + urlencode(values)

    try:
        ws_param = Ws_Param(appid, apikey, apisecret, text, res_id)
        url = 'wss://cn-huabei-1.xf-yun.com/v1/private/voice_clone'
        ws_url = assemble_ws_auth_url(url, "GET", apikey, apisecret)
        
        audio_data = bytearray()
        error_msg = None
        
        def on_message(ws, message):
            nonlocal audio_data, error_msg
            try:
                message = json.loads(message)
                code = message["header"]["code"]
                if code != 0:
                    error_msg = f"Code: {code}, Message: {message.get('message')}"
                    ws.close()
                    return
                
                if "payload" in message:
                    if "audio" in message["payload"] and "audio" in message["payload"]["audio"]:
                        audio = message["payload"]["audio"]["audio"]
                        audio_decoded = base64.b64decode(audio)
                        audio_len = len(audio_decoded)
                        if len(audio_data) == 0 and audio_len > 0:
                            print(f"[Synthesis] First frame header (hex): {audio_decoded[:20].hex()}")
                        audio_data.extend(audio_decoded)
                        
                        status = message["payload"]["audio"]["status"]
                        print(f"[Synthesis] Frame received: status={status}, len={audio_len}, total={len(audio_data)}")
                        
                        # status: 0-第一帧, 1-中间帧, 2-最后一帧
                        if status == 2:
                            print("[Synthesis] Last frame received, closing.")
                            ws.close()
                    else:
                        print(f"[Synthesis] Payload missing audio data: {message['payload'].keys()}")
                        # 某些错误情况下 payload 可能没有 audio 字段
                        if "text" in message["payload"]:
                             print(f"[Synthesis] Text payload received (unexpected): {message['payload']['text']}")
                else:
                    print(f"[Synthesis] No payload in message: {message}")
            except Exception as e:
                print(f"[Synthesis] Error in on_message: {e}")
                error_msg = str(e)
                ws.close()

        def on_error(ws, error):
            nonlocal error_msg
            print(f"[Synthesis] WebSocket Error: {error}")
            error_msg = str(error)

        def on_close(ws, close_status_code, close_msg):
            print(f"[Synthesis] WebSocket Closed: {close_status_code} - {close_msg}")
            pass

        def on_open(ws):
            def run():
                d = {"header": ws_param.CommonArgs,
                     "parameter": ws_param.BusinessArgs,
                     "payload": ws_param.Data}
                json_data = json.dumps(d)
                print(f"[Synthesis] Sending payload (len={len(json_data)})")
                ws.send(json_data)
            
            import threading
            threading.Thread(target=run).start()

        ws = websocket.WebSocketApp(ws_url, on_message=on_message, on_error=on_error, on_close=on_close)
        ws.on_open = on_open
        ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE})
        
        print(f"[Synthesis] Audio data length: {len(audio_data)}")
        
        if error_msg:
            return jsonify({'code': -1, 'message': error_msg}), 500
            
        if len(audio_data) == 0:
            return jsonify({'code': -1, 'message': 'No audio data received from synthesis service'}), 500

        # 返回音频文件
        temp_fd, temp_path = tempfile.mkstemp(suffix='.mp3')
        os.write(temp_fd, audio_data)
        os.close(temp_fd)
        
        # 注册清理函数
        @after_this_request
        def remove_file(response):
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except Exception as e:
                print(f"Error removing temp file: {e}")
            return response
        
        return send_file(temp_path, mimetype='audio/mpeg')
        
    except Exception as e:
        return jsonify({'code': -1, 'message': str(e)}), 500
