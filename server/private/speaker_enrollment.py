import base64
import json
import os
import tempfile
import uuid

import requests
from flask import Blueprint, current_app, jsonify, request
from werkzeug.utils import secure_filename

# 创建蓝图
speaker_enrollment_bp = Blueprint('speaker_enrollment', __name__)

class SpeakerEnrollmentService:
    def __init__(self):
        self.temp_dir = tempfile.gettempdir()
    
    def save_uploaded_file(self, file):
        """保存上传的文件到临时目录"""
        if not file:
            return None
        
        filename = secure_filename(file.filename)
        if not filename:
            filename = f"audio_{uuid.uuid4().hex}.wav"
        
        file_path = os.path.join(self.temp_dir, filename)
        file.save(file_path)
        return file_path
    
    def enroll_speaker(self, server_config, enroll_params):
        """
        声纹注册接口调用
        
        :param server_config: dict, 服务器配置 {"ip": str, "port": str, "url": str}
        :param enroll_params: dict, 注册参数
        :return: dict, 注册结果
        """
        try:
            # 构建请求URL
            if server_config.get('url'):
                enroll_url = server_config['url']
            else:
                ip = server_config.get('ip', 'localhost')
                port = server_config.get('port', '8080')
                uri = server_config.get('uri', '/turing/mspp/v1/specify/enroll')
                enroll_url = f"http://{ip}:{port}{uri}"
            
            # 构建请求数据
            data = {
                "id": enroll_params.get('id', 'default_id'),
                "audio": {
                    "aid": enroll_params.get('aid', f"audio_{uuid.uuid4().hex}"),
                    "bits": enroll_params.get('bits', 16),
                    "chnl": enroll_params.get('chnl', 1),
                    "encoding": enroll_params.get('encoding', 1),
                    "offset": enroll_params.get('offset', 0),
                    "rate": enroll_params.get('rate', 16000),
                    "uri": enroll_params.get('uri')
                }
            }
            
            # 添加可选的分段信息
            if enroll_params.get('segs'):
                data["segs"] = enroll_params['segs']
            
            headers = {'Content-Type': 'application/json'}
            
            # 发送请求
            response = requests.post(enroll_url, headers=headers, data=json.dumps(data), timeout=30)
            
            if response.status_code == 200:
                result = response.json()
                if result.get('state', {}).get('success'):
                    return {
                        'success': True,
                        'data': {
                            'model_buffer': result['body']['spkModel']['modelBuffer'],
                            'model_dim': result['body']['spkModel'].get('modelDim', 512)
                        },
                        'message': '声纹注册成功'
                    }
                else:
                    return {
                        'success': False,
                        'message': f"注册失败: {result.get('state', {}).get('message', '未知错误')}",
                        'data': result
                    }
            else:
                return {
                    'success': False,
                    'message': f"请求失败: HTTP {response.status_code}",
                    'data': response.text
                }
                
        except requests.exceptions.Timeout:
            return {
                'success': False,
                'message': '请求超时，请检查服务器连接'
            }
        except requests.exceptions.ConnectionError:
            return {
                'success': False,
                'message': '连接失败，请检查服务器地址和端口'
            }
        except Exception as e:
            return {
                'success': False,
                'message': f"发生错误: {str(e)}"
            }
    
    def enroll_realtime_speaker(self, server_config, enroll_params, audio_file_path):
        """
        实时声纹注册接口调用
        
        :param server_config: dict, 服务器配置 {"ip": str, "port": str, "uri": str}
        :param enroll_params: dict, 注册参数
        :param audio_file_path: str, 音频文件路径
        :return: dict, 注册结果
        """
        try:
            # 构建请求URL
            ip = server_config.get('ip', '127.0.0.1')
            port = server_config.get('port', '5567')
            uri = server_config.get('uri', '/tuling/vid/v3/doText')
            enroll_url = f"http://{ip}:{port}{uri}"
            
            # 构建param参数
            param_data = {
                "actionName": "grpc-ast",
                "appId": enroll_params.get('appId', ''),
                "bizId": enroll_params.get('bizId', f"bizId{uuid.uuid4().hex[:8]}"),
                "content": [],
                "metaMap": {
                    "name": enroll_params.get('speakerName', '未知说话人')
                },
                "type": "PK_RES"
            }
            
            # 准备multipart/form-data请求
            files = {
                'file': ('audio.wav', open(audio_file_path, 'rb'), 'audio/wav'),
                'param': (None, json.dumps(param_data, ensure_ascii=False))
            }
            
            # 发送请求
            response = requests.post(
                enroll_url,
                files=files,
                timeout=30
            )
            
            # 关闭文件句柄
            files['file'][1].close()
            
            if response.status_code == 200:
                try:
                    result = response.json()
                    return {
                        'success': True,
                        'data': result,
                        'message': '实时声纹注册成功'
                    }
                except json.JSONDecodeError:
                    return {
                        'success': True,
                        'data': {'response_text': response.text},
                        'message': '实时声纹注册完成，但响应格式非JSON'
                    }
            else:
                return {
                    'success': False,
                    'message': f'实时声纹注册失败，状态码: {response.status_code}',
                    'error': response.text
                }
                
        except requests.exceptions.RequestException as e:
            return {
                'success': False,
                'message': f'网络请求失败: {str(e)}'
            }
        except Exception as e:
            return {
                'success': False,
                'message': f'实时声纹注册异常: {str(e)}'
            }

    def cleanup_temp_file(self, file_path):
        """清理临时文件"""
        try:
            if file_path and os.path.exists(file_path):
                os.remove(file_path)
        except Exception as e:
            current_app.logger.warning(f"清理临时文件失败: {e}")

# 创建服务实例
speaker_service = SpeakerEnrollmentService()

@speaker_enrollment_bp.route('/api/speaker-enrollment/enroll', methods=['POST'])
def enroll_speaker():
    """声纹注册接口"""
    try:
        # 获取请求数据
        if request.content_type and 'multipart/form-data' in request.content_type:
            # 处理文件上传
            server_config = {
                'ip': request.form.get('server_ip', 'localhost'),
                'port': request.form.get('server_port', '8080'),
                'uri': request.form.get('server_uri', '/turing/mspp/v1/specify/enroll'),
                'url': request.form.get('server_url', '')
            }
            
            enroll_params = {
                'id': request.form.get('business_id', 'default_id'),
                'aid': request.form.get('audio_id', f"audio_{uuid.uuid4().hex}"),
                'bits': int(request.form.get('bits', 16)),
                'chnl': int(request.form.get('chnl', 1)),
                'encoding': int(request.form.get('encoding', 1)),
                'offset': int(request.form.get('offset', 0)),
                'rate': int(request.form.get('rate', 16000))
            }
            
            # 处理音频文件
            audio_file = request.files.get('audio_file')
            if audio_file:
                # 保存文件并生成file://路径
                temp_file_path = speaker_service.save_uploaded_file(audio_file)
                enroll_params['uri'] = f"file://{temp_file_path}"
            else:
                # 使用HTTP URI
                uri = request.form.get('audio_uri')
                if not uri:
                    return jsonify({
                        'success': False,
                        'message': '请提供音频文件或音频URI'
                    }), 400
                enroll_params['uri'] = uri
            
            # 处理分段信息
            segs_data = request.form.get('segs')
            if segs_data:
                try:
                    enroll_params['segs'] = json.loads(segs_data)
                except json.JSONDecodeError:
                    return jsonify({
                        'success': False,
                        'message': '分段信息格式错误'
                    }), 400
        
        else:
            # 处理JSON请求
            data = request.get_json()
            if not data:
                return jsonify({
                    'success': False,
                    'message': '请求数据格式错误'
                }), 400
            
            server_config = data.get('server_config', {})
            enroll_params = data.get('enroll_params', {})
        
        # 调用声纹注册服务
        result = speaker_service.enroll_speaker(server_config, enroll_params)
        
        # 清理临时文件
        if 'file://' in enroll_params.get('uri', ''):
            temp_file_path = enroll_params['uri'].replace('file://', '')
            speaker_service.cleanup_temp_file(temp_file_path)
        
        return jsonify(result)
        
    except Exception as e:
        current_app.logger.error(f"声纹注册错误: {e}")
        return jsonify({
            'success': False,
            'message': f"服务器错误: {str(e)}"
        }), 500

@speaker_enrollment_bp.route('/api/speaker-enrollment/test-connection', methods=['POST'])
def test_connection():
    """测试服务器连接"""
    try:
        data = request.get_json()
        server_config = data.get('server_config', {})
        
        # 构建测试URL
        if server_config.get('url'):
            test_url = server_config['url']
        else:
            ip = server_config.get('ip', 'localhost')
            port = server_config.get('port', '8080')
            uri = server_config.get('uri', '/turing/mspp/v1/specify/enroll')
            test_url = f"http://{ip}:{port}{uri}"
        
        # 发送测试请求（HEAD请求或简单的连接测试）
        response = requests.head(test_url, timeout=5)
        
        return jsonify({
            'success': True,
            'message': f"连接成功 (HTTP {response.status_code})",
            'url': test_url
        })
        
    except requests.exceptions.Timeout:
        return jsonify({
            'success': False,
            'message': '连接超时，请检查服务器地址和端口'
        })
    except requests.exceptions.ConnectionError:
        return jsonify({
            'success': False,
            'message': '连接失败，请检查服务器地址和端口'
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f"连接测试失败: {str(e)}"
        })

@speaker_enrollment_bp.route('/api/speaker-enrollment/realtime-enroll', methods=['POST'])
def enroll_realtime_speaker():
    """实时声纹注册接口"""
    try:
        # 获取请求数据
        if request.content_type and 'multipart/form-data' in request.content_type:
            # 处理文件上传
            server_config = {
                'ip': request.form.get('server_ip', '127.0.0.1'),
                'port': request.form.get('server_port', '5567'),
                'uri': request.form.get('server_uri', '/tuling/vid/v3/doText')
            }
            
            enroll_params = {
                'appId': request.form.get('app_id', ''),
                'bizId': request.form.get('biz_id', f"bizId{uuid.uuid4().hex[:8]}"),
                'speakerName': request.form.get('speaker_name', '未知说话人')
            }
            
            # 处理音频文件
            audio_file = request.files.get('audio_file')
            if not audio_file:
                return jsonify({
                    'success': False,
                    'message': '请提供音频文件'
                }), 400
            
            # 保存文件
            temp_file_path = speaker_service.save_uploaded_file(audio_file)
            if not temp_file_path:
                return jsonify({
                    'success': False,
                    'message': '文件保存失败'
                }), 500
            
            try:
                # 调用实时声纹注册服务
                result = speaker_service.enroll_realtime_speaker(
                    server_config, 
                    enroll_params, 
                    temp_file_path
                )
                
                return jsonify(result)
                
            finally:
                # 清理临时文件
                speaker_service.cleanup_temp_file(temp_file_path)
        
        else:
            return jsonify({
                'success': False,
                'message': '请使用multipart/form-data格式上传文件'
            }), 400
            
    except Exception as e:
        current_app.logger.error(f"实时声纹注册异常: {e}")
        return jsonify({
            'success': False,
            'message': f"实时声纹注册失败: {str(e)}"
        }), 500

@speaker_enrollment_bp.route('/api/speaker-enrollment/realtime-test-connection', methods=['POST'])
def test_realtime_connection():
    """测试实时声纹注册服务器连接"""
    try:
        data = request.get_json()
        server_config = data.get('server_config', {})
        
        # 构建测试URL
        ip = server_config.get('ip', '127.0.0.1')
        port = server_config.get('port', '5567')
        uri = server_config.get('uri', '/tuling/vid/v3/doText')
        test_url = f"http://{ip}:{port}{uri}"
        
        # 发送测试请求（HEAD请求或简单的连接测试）
        response = requests.head(test_url, timeout=5)
        
        return jsonify({
            'success': True,
            'message': f"连接成功 (HTTP {response.status_code})",
            'url': test_url
        })
        
    except requests.exceptions.Timeout:
        return jsonify({
            'success': False,
            'message': '连接超时，请检查服务器地址和端口'
        })
    except requests.exceptions.ConnectionError:
        return jsonify({
            'success': False,
            'message': '连接失败，请检查服务器地址和端口'
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f"连接测试失败: {str(e)}"
        })