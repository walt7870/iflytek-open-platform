#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
多方言转写模块
提供多方言语音转写功能的API类和路由
"""

import _thread as thread
import base64
import datetime
import hashlib
import hmac
import json
import os
import ssl
import tempfile
import time
from time import mktime
from urllib.parse import urlencode
from wsgiref.handlers import format_date_time

import websocket
from config import get_api_credentials, get_service_url
from dotenv import load_dotenv
from flask import Blueprint, jsonify, request
from werkzeug.utils import secure_filename

try:
    from .audio_converter import AudioConverter
except ImportError:
    from audio_converter import AudioConverter

# 加载环境变量
load_dotenv()

# 创建蓝图
dialect_bp = Blueprint('dialect', __name__)

# 支持的方言列表
DIALECT_LANGUAGES = {
    'cn_cantonese': '粤语',
    'cn_sichuanese': '四川话',
    'cn_shanghainese': '上海话',
    'cn_northeastern': '东北话',
    'cn_henan': '河南话',
    'cn_tianjin': '天津话',
    'cn_anhui': '安徽话',
    'cn_shandong': '山东话',
    'cn_hubei': '湖北话',
    'cn_shanxi': '山西话',
}

# 帧状态标识
STATUS_FIRST_FRAME = 0  # 第一帧的标识
STATUS_CONTINUE_FRAME = 1  # 中间帧标识
STATUS_LAST_FRAME = 2  # 最后一帧的标识


class Ws_Param(object):
    """WebSocket参数类，用于生成鉴权URL和处理方言参数"""
    
    def __init__(self, APPID, APIKey, APISecret, AudioFile, hotwords=None):
        """初始化参数
        
        Args:
            APPID: 开放平台应用ID
            APIKey: 开放平台应用APIKey
            APISecret: 开放平台应用APISecret
            AudioFile: 音频文件路径
            hotwords: 热词列表，可选参数
        """
        self.APPID = APPID
        self.APIKey = APIKey
        self.APISecret = APISecret
        self.AudioFile = AudioFile
        self.hotwords = hotwords
        
        # 设置方言参数
        accent = "mulacc"  # 默认使用多方言免切换模式
        
        self.iat_params = {
            "domain": "slm", 
            "language": "zh_cn", 
            "accent": accent,
            "result": {
                "encoding": "utf8",
                "compress": "raw",
                "format": "json"
            }
        }
        
        # 添加热词参数（dhw）
        if hotwords and len(hotwords) > 0:
            # 格式：dhw=编码;热词1|热词2
            hotwords_str = "|".join(hotwords)
            self.iat_params["dhw"] = f"utf-8;{hotwords_str}"
            print(f"设置热词: {self.iat_params['dhw']}")

    def create_url(self):
        """生成鉴权URL"""
        url = get_service_url('dialect')
        # 生成RFC1123格式的时间戳
        now = datetime.datetime.now()
        date = format_date_time(mktime(now.timetuple()))

        # 拼接字符串
        signature_origin = "host: " + "iat.cn-huabei-1.xf-yun.com" + "\n"
        signature_origin += "date: " + date + "\n"
        signature_origin += "GET " + "/v1 " + "HTTP/1.1"
        
        # 进行hmac-sha256进行加密
        signature_sha = hmac.new(self.APISecret.encode('utf-8'), signature_origin.encode('utf-8'),
                               digestmod=hashlib.sha256).digest()
        signature_sha = base64.b64encode(signature_sha).decode(encoding='utf-8')

        authorization_origin = "api_key=\"%s\", algorithm=\"%s\", headers=\"%s\", signature=\"%s\"" % (
            self.APIKey, "hmac-sha256", "host date request-line", signature_sha)

        authorization = base64.b64encode(authorization_origin.encode('utf-8')).decode(encoding='utf-8')
        # 将请求的鉴权参数组合为字典
        v = {
            "authorization": authorization,
            "date": date,
            "host": "iat.cn-huabei-1.xf-yun.com"
        }
        # 拼接鉴权参数，生成url
        url = url + '?' + urlencode(v)

        # 此处打印出建立连接时候的url,参考本demo的时候可取消上方打印的注释，比对相同参数时生成的url与自己代码生成的url是否一致
        print('websocket url :', url)
        return url


class WebSocketDialectTranscription:
    """使用WebSocket进行方言转写的类"""
    
    def __init__(self, appid, api_key, api_secret, audio_file_path, hotwords=None):
        """初始化转写类
        
        Args:
            appid: 开放平台应用ID
            api_key: 开放平台应用APIKey
            api_secret: 开放平台应用APISecret
            audio_file_path: 音频文件路径
            hotwords: 热词列表，可选参数
        """
        self.appid = appid
        self.api_key = api_key
        self.api_secret = api_secret
        self.audio_file_path = audio_file_path
        self.hotwords = hotwords
        self.result_text = ""
        self.result_segments = []
        self.ws_param = None
        self.ws_url = None
        self.ws = None
        self.is_finished = False
        self.error_msg = None
    
    def _on_message(self, ws, message):
        """处理接收到的WebSocket消息"""
        message = json.loads(message)
        code = message["header"]["code"]
        status = message["header"]["status"]
        
        if code != 0:
            print(f"请求错误：{code}")
            self.error_msg = f"请求错误，错误码：{code}"
            ws.close()
            return
        
        payload = message.get("payload")
        if payload:
            text = payload["result"]["text"]
            text = json.loads(str(base64.b64decode(text), "utf8"))
            text_ws = text['ws']
            result = ''
            for i in text_ws:
                for j in i["cw"]:
                    w = j["w"]
                    result += w
            print("实时转写结果:", result)
            self.result_text += result
            
            # 检测方言类型
            detected_dialect = 'mulacc'  # 默认值
            
            # 尝试从不同位置获取方言信息
            try:
                # 优先从主消息中获取方言信息
                if 'dialect' in message:
                    detected_dialect = message['dialect']
                elif 'accent' in message:
                    detected_dialect = message['accent']
                # 从text中获取方言信息
                elif 'dialect' in text:
                    detected_dialect = text['dialect']
                elif 'accent' in text:
                    detected_dialect = text['accent']
                # 从payload中获取方言信息
                elif payload and 'dialect' in payload:
                    detected_dialect = payload['dialect']
                elif payload and 'accent' in payload:
                    detected_dialect = payload['accent']
            except Exception as e:
                print(f"检测方言类型时出错: {e}")
            
            # 存储分段结果
            if result.strip():  # 只有当结果不为空时才存储
                self.result_segments.append({
                    'text': result,
                    'dialect': detected_dialect,
                    'timestamp': int(time.time() * 1000)  # 毫秒时间戳
                })
        
        if status == 2:
            self.is_finished = True
            ws.close()
    
    def _on_error(self, ws, error):
        """处理WebSocket错误"""
        print("### error:", error)
        self.error_msg = f"连接错误: {error}"
    
    def _on_close(self, ws, close_status_code, close_msg):
        """处理WebSocket关闭"""
        print("### closed ###")
    
    def _on_open(self, ws):
        """处理WebSocket连接建立"""
        def run(*args):
            frameSize = 1280  # 每一帧的音频大小
            intervel = 0.04  # 发送音频间隔(单位:s)
            status = STATUS_FIRST_FRAME  # 音频的状态信息，标识音频是第一帧，还是中间帧、最后一帧

            with open(self.ws_param.AudioFile, "rb") as fp:
                while True:
                    buf = fp.read(frameSize)
                    if not buf:
                        status = STATUS_LAST_FRAME
                    
                    # 音频编码
                    audio = str(base64.b64encode(buf), 'utf-8') if buf else ''

                    # 第一帧处理
                    if status == STATUS_FIRST_FRAME:
                        d = {
                            "header": {
                                "status": 0,
                                "app_id": self.ws_param.APPID
                            },
                            "parameter": {
                                "iat": self.ws_param.iat_params
                            },
                            "payload": {
                                "audio": {
                                    "audio": audio, 
                                    "sample_rate": 16000, 
                                    "encoding": "raw"
                                }
                            }
                        }
                        ws.send(json.dumps(d))
                        status = STATUS_CONTINUE_FRAME
                    # 中间帧处理
                    elif status == STATUS_CONTINUE_FRAME:
                        d = {
                            "header": {
                                "status": 1,
                                "app_id": self.ws_param.APPID
                            },
                            "payload": {
                                "audio": {
                                    "audio": audio, 
                                    "sample_rate": 16000, 
                                    "encoding": "raw"
                                }
                            }
                        }
                        ws.send(json.dumps(d))
                    # 最后一帧处理
                    elif status == STATUS_LAST_FRAME:
                        d = {
                            "header": {
                                "status": 2,
                                "app_id": self.ws_param.APPID
                            },
                            "payload": {
                                "audio": {
                                    "audio": audio, 
                                    "sample_rate": 16000, 
                                    "encoding": "raw"
                                }
                            }
                        }
                        ws.send(json.dumps(d))
                        break

                    # 模拟音频采样间隔
                    time.sleep(intervel)

        thread.start_new_thread(run, ())
    
    def transcribe(self):
        """执行方言转写"""
        try:
            # 创建WebSocket参数对象
            self.ws_param = Ws_Param(
                APPID=self.appid,
                APIKey=self.api_key,
                APISecret=self.api_secret,
                AudioFile=self.audio_file_path,
                hotwords=self.hotwords
            )
            
            # 生成WebSocket URL
            self.ws_url = self.ws_param.create_url()
            print("WebSocket URL:", self.ws_url)
            
            # 创建WebSocket连接
            websocket.enableTrace(False)
            self.ws = websocket.WebSocketApp(
                self.ws_url,
                on_message=self._on_message,
                on_error=self._on_error,
                on_close=self._on_close
            )
            self.ws.on_open = self._on_open
            
            # 运行WebSocket连接
            self.ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE})
            
            # 检查转写结果
            if self.error_msg:
                return {"error": self.error_msg}
            
            if not self.is_finished:
                return {"error": "转写未正常完成"}
            
            return {
                "success": True,
                "text": self.result_text,
                "segments": self.result_segments
            }
            
        except Exception as e:
            print(f"转写过程中出错: {e}")
            return {"error": f"转写过程中出错: {str(e)}"}


def get_credentials():
    """从环境变量获取API凭证"""
    return {
        'appid': os.environ.get('TRANSCRIBE_APPID', ''),
        'api_key': os.environ.get('TRANSCRIBE_KEY', ''),  # 使用TRANSCRIBE_KEY作为APIKey
        'api_secret': os.environ.get('TRANSCRIBE_SECRET_KEY', '')  # 使用TRANSCRIBE_SECRET_KEY作为APISecret
    }


@dialect_bp.route('/api/dialects', methods=['GET'])
def get_dialects():
    """获取支持的方言列表"""
    return jsonify(DIALECT_LANGUAGES)


@dialect_bp.route('/api/dialect_transcribe', methods=['POST'])
def dialect_transcribe():
    """处理方言转写请求"""
    try:
        # 检查是否有文件上传
        if 'audio' not in request.files:
            return jsonify({'error': '没有上传音频文件'}), 400
            
        audio_file = request.files['audio']
        if audio_file.filename == '':
            return jsonify({'error': '没有选择音频文件'}), 400
            
        # 获取热词参数
        hotwords = None
        if 'hotwords' in request.form:
            try:
                hotwords_data = request.form['hotwords']
                hotwords = json.loads(hotwords_data)
                print(f"[方言转写] 接收到热词: {hotwords}")
            except json.JSONDecodeError:
                print("[方言转写] 热词JSON解析失败")
                hotwords = None
        
        # 获取热词级别参数
        hotword_level = request.form.get('hotwordLevel', 'none')
        print(f"[方言转写] 热词级别: {hotword_level}")
        
        # 如果热词级别为none，则不使用热词
        if hotword_level == 'none':
            hotwords = None
            print(f"[方言转写] 热词级别为none，取消热词使用")
        
        # 获取替换词参数
        replace_words = request.form.get('replaceWords', '')
        print(f"[方言转写] 替换词: {replace_words}")
        
        # 获取全局替换参数
        global_replace = request.form.get('globalReplace', 'false').lower() == 'true'
        print(f"[方言转写] 全局替换: {global_replace}")
            
        # 保存上传的文件
        temp_dir = tempfile.mkdtemp()
        original_file_path = os.path.join(temp_dir, audio_file.filename)
        audio_file.save(original_file_path)
        
        # 音频格式转换
        converted_file_path = original_file_path
        conversion_error = None
        
        # 检查是否需要转换音频格式
        if not AudioConverter.is_wav_or_pcm(original_file_path):
            print(f"[多方言转写] 检测到非WAV/PCM格式，开始转换: {audio_file.filename}")
            converted_file_path, conversion_error = AudioConverter.convert_to_wav(original_file_path)
            
            if conversion_error:
                print(f"[多方言转写] 音频转换失败: {conversion_error}")
                # 清理临时文件
                try:
                    os.remove(original_file_path)
                    os.rmdir(temp_dir)
                except:
                    pass
                return jsonify({'error': f'音频格式转换失败: {conversion_error}'}), 400
            else:
                print(f"[多方言转写] 音频转换成功: {converted_file_path}")
        else:
            print(f"[多方言转写] 音频格式无需转换: {audio_file.filename}")
        
        # 获取API凭证
        credentials = get_credentials()
        if not credentials['appid'] or not credentials['api_key'] or not credentials['api_secret']:
            return jsonify({'error': '未配置API凭证，请在.env文件中设置TRANSCRIBE_APPID、TRANSCRIBE_KEY和TRANSCRIBE_SECRET_KEY'}), 500
        
        # 使用WebSocket方式进行方言转写
        transcriber = WebSocketDialectTranscription(
            appid=credentials['appid'],
            api_key=credentials['api_key'],
            api_secret=credentials['api_secret'],
            audio_file_path=converted_file_path,
            hotwords=hotwords
        )
        result = transcriber.transcribe()
        
        # 清理临时文件
        try:
            # 删除原始文件
            if os.path.exists(original_file_path):
                os.remove(original_file_path)
            
            # 如果转换了文件，也要删除转换后的文件
            if converted_file_path != original_file_path and os.path.exists(converted_file_path):
                os.remove(converted_file_path)
            
            # 删除临时目录
            os.rmdir(temp_dir)
        except Exception as e:
            print(f"[多方言转写] 清理临时文件失败: {e}")
            pass
            
        if 'error' in result:
            return jsonify({'error': result['error']}), 500
        
        # 如果启用了全局替换且有替换词设置，则对结果进行替换处理
        final_text = result.get('text', '')
        if global_replace and replace_words.strip():
            print(f"[方言转写] 开始执行全局替换")
            # 按行分割替换词设置
            replace_lines = replace_words.strip().split('\n')
            for line in replace_lines:
                line = line.strip()
                # 检查是否包含冒号分隔符
                if line and ':' in line:
                    # 分割被替换词和替换词
                    parts = line.split(':', 1)  # 只分割第一个冒号
                    if len(parts) == 2:
                        old_word = parts[0].strip()
                        new_word = parts[1].strip()
                        # 执行全局替换（如果被替换词和替换词都不为空）
                        if old_word and new_word:
                            final_text = final_text.replace(old_word, new_word)
                            print(f"[方言转写] 替换: '{old_word}' -> '{new_word}'")
            
            # 更新结果中的文本
            result['text'] = final_text
            print(f"[方言转写] 全局替换完成")
            
        return jsonify({
            'success': True,
            'result': result,
            'message': '方言转写完成',
            'hotwords_used': hotwords is not None,
            'hotword_level': hotword_level,
            'replace_words': replace_words,
            'global_replace': global_replace
        })
            
    except Exception as e:
        print(f"方言转写处理错误: {e}")
        return jsonify({'error': f'处理请求时出错: {str(e)}'}), 500


def batch_transcribe_folder(folder_path, output_dir=None, hotwords=None, replace_words=None, global_replace=False):
    """
    批量处理文件夹中的wav文件进行方言转写
    
    Args:
        folder_path: 包含wav文件的文件夹路径
        output_dir: 输出目录，如果为None则在源文件夹创建output子目录
        hotwords: 热词列表，可选参数
        replace_words: 替换词设置，格式为"旧词:新词"的多行文本
        global_replace: 是否启用全局替换
    
    Returns:
        dict: 包含处理结果的字典
    """
    try:
        # 检查文件夹是否存在
        if not os.path.exists(folder_path):
            return {'error': f'文件夹不存在: {folder_path}'}
        
        # 设置输出目录
        if output_dir is None:
            output_dir = os.path.join(folder_path, 'output')
        
        # 创建输出目录
        os.makedirs(output_dir, exist_ok=True)
        
        # 获取文件夹中的所有wav文件
        wav_files = []
        for file in os.listdir(folder_path):
            if file.lower().endswith(('.wav', '.WAV')):
                wav_files.append(os.path.join(folder_path, file))
        
        if not wav_files:
            return {'error': '文件夹中没有找到wav文件'}
        
        print(f"[批量转写] 找到 {len(wav_files)} 个wav文件")
        
        # 获取API凭证
        credentials = get_credentials()
        if not credentials['appid'] or not credentials['api_key'] or not credentials['api_secret']:
            return {'error': '未配置API凭证，请在.env文件中设置TRANSCRIBE_APPID、TRANSCRIBE_KEY和TRANSCRIBE_SECRET_KEY'}
        
        # 存储所有转写结果
        all_results = []
        successful_count = 0
        failed_count = 0
        
        # 创建整合文件
        combined_output_path = os.path.join(output_dir, 'combined_transcription.txt')
        
        with open(combined_output_path, 'w', encoding='utf-8') as combined_file:
            combined_file.write(f"批量转写结果汇总\n")
            combined_file.write(f"处理时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            combined_file.write(f"="*50 + "\n\n")
            
            # 逐个处理wav文件
            for i, wav_file in enumerate(wav_files, 1):
                file_name = os.path.basename(wav_file)
                file_name_without_ext = os.path.splitext(file_name)[0]
                
                print(f"[批量转写] 处理第 {i}/{len(wav_files)} 个文件: {file_name}")
                
                try:
                    # 音频格式转换（如果需要）
                    converted_file_path = wav_file
                    conversion_error = None
                    
                    if not AudioConverter.is_wav_or_pcm(wav_file):
                        print(f"[批量转写] 检测到非WAV/PCM格式，开始转换: {file_name}")
                        converted_file_path, conversion_error = AudioConverter.convert_to_wav(wav_file)
                        
                        if conversion_error:
                            print(f"[批量转写] 音频转换失败: {conversion_error}")
                            failed_count += 1
                            continue
                    
                    # 创建转写器
                    transcriber = WebSocketDialectTranscription(
                        appid=credentials['appid'],
                        api_key=credentials['api_key'],
                        api_secret=credentials['api_secret'],
                        audio_file_path=converted_file_path,
                        hotwords=hotwords
                    )
                    
                    # 执行转写
                    result = transcriber.transcribe()
                    
                    # 清理转换后的临时文件
                    if converted_file_path != wav_file and os.path.exists(converted_file_path):
                        try:
                            os.remove(converted_file_path)
                        except:
                            pass
                    
                    if 'error' in result:
                        print(f"[批量转写] 转写失败: {result['error']}")
                        failed_count += 1
                        continue
                    
                    # 获取转写文本
                    transcribed_text = result.get('text', '')
                    
                    # 如果启用了全局替换且有替换词设置，则对结果进行替换处理
                    if global_replace and replace_words and replace_words.strip():
                        print(f"[批量转写] 对文件 {file_name} 执行全局替换")
                        # 按行分割替换词设置
                        replace_lines = replace_words.strip().split('\n')
                        for line in replace_lines:
                            line = line.strip()
                            # 检查是否包含冒号分隔符
                            if line and ':' in line:
                                # 分割被替换词和替换词
                                parts = line.split(':', 1)  # 只分割第一个冒号
                                if len(parts) == 2:
                                    old_word = parts[0].strip()
                                    new_word = parts[1].strip()
                                    # 执行全局替换（如果被替换词和替换词都不为空）
                                    if old_word and new_word:
                                        transcribed_text = transcribed_text.replace(old_word, new_word)
                                        print(f"[批量转写] 替换: '{old_word}' -> '{new_word}'")
                    
                    # 保存单个文件的转写结果
                    individual_output_path = os.path.join(output_dir, f'{file_name_without_ext}_transcription.txt')
                    with open(individual_output_path, 'w', encoding='utf-8') as individual_file:
                        individual_file.write(f"文件名: {file_name}\n")
                        individual_file.write(f"转写时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                        individual_file.write(f"热词使用: {'是' if hotwords else '否'}\n")
                        individual_file.write(f"全局替换: {'是' if global_replace else '否'}\n")
                        individual_file.write(f"-"*30 + "\n")
                        individual_file.write(transcribed_text)
                    
                    # 写入整合文件
                    combined_file.write(f"文件名: {file_name}\n")
                    combined_file.write(f"-"*30 + "\n")
                    combined_file.write(transcribed_text + "\n\n")
                    
                    # 记录结果
                    all_results.append({
                        'file_name': file_name,
                        'success': True,
                        'text': transcribed_text,
                        'output_file': individual_output_path
                    })
                    
                    successful_count += 1
                    print(f"[批量转写] 文件 {file_name} 转写完成")
                    
                except Exception as e:
                    print(f"[批量转写] 处理文件 {file_name} 时出错: {e}")
                    failed_count += 1
                    
                    # 记录失败结果
                    all_results.append({
                        'file_name': file_name,
                        'success': False,
                        'error': str(e)
                    })
                    
                    # 在整合文件中记录失败信息
                    combined_file.write(f"文件名: {file_name}\n")
                    combined_file.write(f"-"*30 + "\n")
                    combined_file.write(f"转写失败: {str(e)}\n\n")
            
            # 写入汇总信息
            combined_file.write(f"\n" + "="*50 + "\n")
            combined_file.write(f"处理汇总:\n")
            combined_file.write(f"总文件数: {len(wav_files)}\n")
            combined_file.write(f"成功: {successful_count}\n")
            combined_file.write(f"失败: {failed_count}\n")
            combined_file.write(f"完成时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        
        print(f"[批量转写] 批量处理完成，成功: {successful_count}, 失败: {failed_count}")
        print(f"[批量转写] 整合文件保存至: {combined_output_path}")
        
        return {
            'success': True,
            'total_files': len(wav_files),
            'successful_count': successful_count,
            'failed_count': failed_count,
            'output_directory': output_dir,
            'combined_file': combined_output_path,
            'results': all_results
        }
        
    except Exception as e:
        print(f"[批量转写] 批量处理过程中出错: {e}")
        return {'error': f'批量处理过程中出错: {str(e)}'}


if __name__ == '__main__':
    """
    命令行使用示例:
    python dialect_transcription.py
    """
    # 示例用法
    folder_path = input("请输入包含wav文件的文件夹路径: ").strip()
    if folder_path and os.path.exists(folder_path):
        print("开始批量转写...")
        result = batch_transcribe_folder(folder_path)
        
        if 'error' in result:
            print(f"处理失败: {result['error']}")
        else:
            print(f"处理完成!")
            print(f"总文件数: {result['total_files']}")
            print(f"成功: {result['successful_count']}")
            print(f"失败: {result['failed_count']}")
            print(f"输出目录: {result['output_directory']}")
            print(f"整合文件: {result['combined_file']}")
    else:
        print("文件夹路径无效或不存在")