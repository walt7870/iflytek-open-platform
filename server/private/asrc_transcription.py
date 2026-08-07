import json
import os
import tempfile
import threading
import time

import requests
from flask import Blueprint, jsonify, request
from flask_socketio import emit

asrc_transcription_bp = Blueprint('asrc_transcription', __name__)

class AsrcTranscriptionService:
    def __init__(self, socketio):
        self.socketio = socketio
        self.temp_files = []
    
    def save_uploaded_file(self, file):
        """保存上传的文件到临时目录"""
        try:
            # 创建临时文件
            temp_fd, temp_path = tempfile.mkstemp(suffix='.wav')
            os.close(temp_fd)
            
            # 保存文件
            file.save(temp_path)
            self.temp_files.append(temp_path)
            
            return temp_path
        except Exception as e:
            raise Exception(f"文件保存失败: {str(e)}")
    
    def cleanup_temp_files(self):
        """清理临时文件"""
        for temp_path in self.temp_files:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except Exception as e:
                print(f"清理临时文件失败: {e}")
        self.temp_files.clear()
    
    def call_asrc_api(self, server_config, transcription_params, session_id):
        """调用非实时转写API"""
        try:
            # 构建请求URL
            ip = server_config.get('ip', 'localhost')
            port = server_config.get('port', '8080')
            uri = server_config.get('uri', '/tuling/asrc/v3/process')
            url = f"http://{ip}:{port}{uri}"
            
            # 构建请求数据
            data = {
                "id": transcription_params.get('app_id', 'default_app'),
                "audio": {
                    "aid": transcription_params.get('audio_id', 'audio_001'),
                    "bits": int(transcription_params.get('bits', 16)),
                    "chnl": int(transcription_params.get('channels', 1)),
                    "encoding": int(transcription_params.get('encoding', 1)),
                    "offset": int(transcription_params.get('offset', 0)),
                    "rate": int(transcription_params.get('sample_rate', 16000)),
                    "uri": transcription_params.get('audio_uri')
                },
                "params": {
                    "language": transcription_params.get('language', 'zh_cn'),
                    "punc": transcription_params.get('punc', True),
                    "nbest": int(transcription_params.get('nbest', 1)),
                    "wbest": int(transcription_params.get('wbest', 1))
                }
            }
            
            # 添加VAD参数
            if transcription_params.get('vad_enable'):
                data["params"]["vad"] = {
                    "enable": True,
                    "mode": int(transcription_params.get('vad_mode', 1)),
                    "front_time": int(transcription_params.get('vad_front_time', 300)),
                    "back_time": int(transcription_params.get('vad_back_time', 300))
                }
            
            # 添加热词
            hot_words = transcription_params.get('hot_words', '')
            if hot_words:
                hot_words_list = [word.strip() for word in hot_words.split(',') if word.strip()]
                if hot_words_list:
                    data["params"]["hot_words"] = hot_words_list
            
            # 添加声纹参数
            mspp_params = transcription_params.get('mspp_params', '')
            if mspp_params:
                mspp_list = [param.strip() for param in mspp_params.split(',') if param.strip()]
                if mspp_list:
                    data["params"]["mspp_params"] = mspp_list
            
            # 发送实时状态更新
            print(f"[DEBUG] 发送状态更新到前端，session_id: {session_id}")
            self.socketio.emit('transcription_status', {
                'status': 'processing',
                'message': '正在发送转写请求...',
                'session_id': session_id
            })
            
            # 发送请求
            headers = {'Content-Type': 'application/json'}
            response = requests.post(url, headers=headers, json=data, timeout=6000)  # 设置超时时间为10分钟
            
            if response.status_code == 200:
                result = response.json()
                print(f"[DEBUG] API调用成功，返回结果: {result}")
                
                # 发送成功结果
                print(f"[DEBUG] 发送转写结果到前端，session_id: {session_id}")
                self.socketio.emit('transcription_result', {
                    'status': 'success',
                    'data': result,
                    'session_id': session_id,
                    'raw_response': result,
                    'status_code': response.status_code
                })
                print(f"[DEBUG] WebSocket事件已发送")
                
                return {'success': True, 'data': result}
            else:
                error_msg = f"API调用失败: HTTP {response.status_code} - {response.text}"
                print(f"[ERROR] {error_msg}")
                
                # 构建详细错误信息
                error_data = {
                    'status': 'error',
                    'error': error_msg,
                    'session_id': session_id,
                    'error_code': response.status_code,
                    'error_message': f'HTTP {response.status_code} 错误',
                    'raw_response': response.text
                }
                
                # 尝试解析响应中的错误信息
                try:
                    error_response = response.json()
                    if 'error' in error_response:
                        error_data['error'] = error_response['error']
                    if 'message' in error_response:
                        error_data['error_message'] = error_response['message']
                    if 'code' in error_response:
                        error_data['error_code'] = error_response['code']
                    error_data['raw_response'] = error_response
                except:
                    pass
                
                # 发送错误结果
                print(f"[DEBUG] 发送错误结果到前端，session_id: {session_id}")
                self.socketio.emit('transcription_result', error_data)
                
                return {'success': False, 'error': error_msg}
                
        except requests.exceptions.Timeout:
            error_msg = "请求超时，请检查网络连接和服务器状态"
            self.socketio.emit('transcription_result', {
                'status': 'error',
                'error': error_msg,
                'session_id': session_id
            })
            return {'success': False, 'error': error_msg}
            
        except Exception as e:
            error_msg = f"转写请求失败: {str(e)}"
            # 发送详细异常错误到前端
            error_data = {
                'status': 'error',
                'error': error_msg,
                'session_id': session_id,
                'error_code': 'EXCEPTION',
                'error_message': str(e),
                'exception_type': type(e).__name__,
                'raw_response': {
                    'exception': str(e),
                    'type': type(e).__name__
                }
            }
            self.socketio.emit('transcription_result', error_data)
            return {'success': False, 'error': error_msg}

# 全局服务实例
asrc_service = None

def init_asrc_service(socketio):
    global asrc_service
    asrc_service = AsrcTranscriptionService(socketio)

@asrc_transcription_bp.route('/api/asrc-transcription/transcribe', methods=['POST'])
def transcribe_audio():
    """非实时转写接口"""
    try:
        # 获取会话ID
        session_id = request.form.get('session_id', 'default_session')
        
        # 获取服务器配置
        server_config = {
            'ip': request.form.get('server_ip', 'localhost'),
            'port': request.form.get('server_port', '8080'),
            'uri': request.form.get('server_uri', '/tuling/asrc/v3/process')
        }
        
        # 获取转写参数
        transcription_params = {
            'app_id': request.form.get('app_id', 'default_app'),
            'audio_id': request.form.get('audio_id', 'audio_001'),
            'sample_rate': request.form.get('sample_rate', '16000'),
            'bits': request.form.get('bits', '16'),
            'channels': request.form.get('channels', '1'),
            'encoding': request.form.get('encoding', '1'),
            'offset': request.form.get('offset', '0'),
            'language': request.form.get('language', 'zh_cn'),
            'punc': request.form.get('punc') == 'true',
            'nbest': request.form.get('nbest', '1'),
            'wbest': request.form.get('wbest', '1'),
            'vad_enable': request.form.get('vad_enable') == 'true',
            'vad_mode': request.form.get('vad_mode', '1'),
            'vad_front_time': request.form.get('vad_front_time', '300'),
            'vad_back_time': request.form.get('vad_back_time', '300'),
            'hot_words': request.form.get('hot_words', ''),
            'mspp_params': request.form.get('mspp_params', '')
        }
        
        # 处理音频源
        audio_source_type = request.form.get('audio_source_type', 'file')
        
        if audio_source_type == 'file':
            # 文件上传
            if 'audio_file' not in request.files:
                return jsonify({'success': False, 'error': '未选择音频文件'}), 400
            
            file = request.files['audio_file']
            if file.filename == '':
                return jsonify({'success': False, 'error': '未选择音频文件'}), 400
            
            # 保存文件并获取路径
            temp_path = asrc_service.save_uploaded_file(file)
            transcription_params['audio_uri'] = f"file://{temp_path}"
            
        elif audio_source_type == 'uri':
            # HTTP URI
            audio_uri = request.form.get('audio_uri', '').strip()
            if not audio_uri:
                return jsonify({'success': False, 'error': '请输入音频URI地址'}), 400
            
            transcription_params['audio_uri'] = audio_uri
        else:
            return jsonify({'success': False, 'error': '无效的音频源类型'}), 400
        
        # 在后台线程中执行转写
        def async_transcribe():
            try:
                result = asrc_service.call_asrc_api(server_config, transcription_params, session_id)
                print(f"[DEBUG] 转写完成，结果: {result}")
            except Exception as e:
                print(f"[ERROR] 转写过程中出现异常: {str(e)}")
                # 发送错误结果到前端
                asrc_service.socketio.emit('transcription_result', {
                    'status': 'error',
                    'error': f'转写过程异常: {str(e)}',
                    'session_id': session_id
                })
            finally:
                # 清理临时文件
                if audio_source_type == 'file':
                    asrc_service.cleanup_temp_files()
        
        thread = threading.Thread(target=async_transcribe)
        thread.daemon = True
        thread.start()
        
        return jsonify({
            'success': True, 
            'message': '转写任务已启动，请等待结果',
            'session_id': session_id
        })
        
    except Exception as e:
        return jsonify({'success': False, 'error': f'转写失败: {str(e)}'}), 500

@asrc_transcription_bp.route('/kfpt/api/asrc-transcription/test-connection', methods=['POST'])
def test_connection():
    """测试服务器连接"""
    try:
        data = request.get_json()
        server_config = data.get('server_config', {})
        
        # 构建测试URL
        ip = server_config.get('ip', 'localhost')
        port = server_config.get('port', '8080')
        uri = server_config.get('uri', '/tuling/asrc/v3/process')
        test_url = f"http://{ip}:{port}{uri}"
        
        # 发送测试请求（HEAD请求或简单的连接测试）
        response = requests.head(test_url, timeout=10)
        
        if response.status_code in [200, 405, 404]:  # 405表示方法不允许但服务器可达
            return jsonify({
                'success': True, 
                'message': f'服务器连接成功 (HTTP {response.status_code})',
                'url': test_url
            })
        else:
            return jsonify({
                'success': False, 
                'error': f'服务器响应异常: HTTP {response.status_code}',
                'url': test_url
            })
            
    except requests.exceptions.Timeout:
        return jsonify({
            'success': False, 
            'error': '连接超时，请检查服务器地址和网络连接'
        })
    except requests.exceptions.ConnectionError:
        return jsonify({
            'success': False, 
            'error': '无法连接到服务器，请检查IP地址和端口'
        })
    except Exception as e:
        return jsonify({
            'success': False, 
            'error': f'连接测试失败: {str(e)}'
        })