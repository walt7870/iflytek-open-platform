#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
多语种识别模块
提供多语种语音识别功能的API类和路由
"""

import base64
import json
import os
import tempfile
import time
import hmac
import hashlib
from urllib.parse import quote, urlencode
from datetime import datetime
from time import mktime
from wsgiref.handlers import format_date_time
import websocket
import threading
from dotenv import load_dotenv
from flask import Blueprint, jsonify, request
from flask_socketio import emit
import logging
from config import get_service_url, get_api_credentials, server_config

# 加载环境变量
load_dotenv()

# 创建蓝图
language_detection_bp = Blueprint('language_detection', __name__)


class WebSocketLanguageDetection:
    """使用WebSocket进行语种识别的类"""
    
    def __init__(self, file_path):
        """初始化语种识别类
        
        Args:
            file_path: 音频文件路径
        """
        self.file_path = file_path
        
        # 从配置获取服务地址
        config = server_config.LANGUAGE_DETECTION
        self.ip = config.host
        self.port = config.port
        self.path = config.path
        self.protocol = config.protocol
        
        # 获取API凭证
        credentials = get_api_credentials('language_detection')
        self.appid = credentials.get('appid') or os.getenv('LANGUAGE_DETECTION_APPID')
        self.api_key = credentials.get('api_key') or os.getenv('LANGUAGE_DETECTION_KEY')
        self.api_secret = credentials.get('api_secret') or os.getenv('LANGUAGE_DETECTION_SECRET')
        
        if not all([self.appid, self.api_key, self.api_secret]):
            raise ValueError("请在.env文件中配置语言检测API凭证")
            
        self.ws_url = f"ws://{self.ip}:{self.port}/tuling/ast/v3"
        self.results = []
        self.detected_language = ""
        
    def _create_url(self):
        """创建WebSocket连接URL"""
        # 直接返回WebSocket URL，不需要额外的鉴权参数
        return self.ws_url
    
    def _on_message(self, ws, message):
        """收到websocket消息的回调"""
        try:
            response = json.loads(message)
            
            # 检查响应状态
            if response.get("header", {}).get("code", -1) != 0:
                print(f"识别错误: {response}")
                ws.close()
                return
                
            # 检查是否有结果
            payload = response.get("payload", {})
            result = payload.get("result", {})
            
            # 检查是否识别结束
            if response.get("header", {}).get("status") == 2:
                ws.close()
            
            # 提取识别结果
            if result and "ws" in result and result["ws"]:
                # 获取识别的语种
                if len(result["ws"]) > 0 and len(result["ws"][0]["cw"]) > 0:
                    lg = result["ws"][0]["cw"][0].get("lg", "")
                    if lg and not self.detected_language:  # 只在第一次保存语种
                        self.detected_language = lg
                        print(f"识别音频语种为：{lg}")
                
                # 处理句子结果
                if result.get("msgtype") == "sentence":
                    result_text = ""
                    for ws_item in result["ws"]:
                        if "cw" in ws_item and ws_item["cw"]:
                            result_text += ws_item["cw"][0].get("w", "")
                    if result_text:
                        self.results.append(result_text)
                        print(f"转写结果: {result_text}")
        except Exception as e:
            print(f"处理消息时出错: {e}")
            print(f"原始消息: {message}")
            ws.close()
    
    def _on_error(self, ws, error):
        """websocket错误的回调"""
        print(f"识别错误: {error}")
    
    def _on_close(self, ws, close_status_code, close_msg):
        """websocket关闭的回调"""
        print("识别连接已关闭")
    
    def _on_open(self, ws):
        """websocket连接建立的回调"""
        print("识别连接已建立")
        
        # 构建请求对象，参考Java代码的格式
        request = {
            "header": {
                "traceId": "demo8888888",
                "appId": self.appid,
                "bizId": "12345",
                "status": 0  # 0-第一帧音频
            },
            "parameter": {
                "engine": {}
            },
            "payload": {
                "audio": {
                    "audio": ""
                }
            }
        }
        
        # 读取音频文件
        with open(self.file_path, 'rb') as f:
            audio_data = f.read()
        
        # 发送音频数据
        frameSize = 1280  # 每一帧音频的大小，与Java代码保持一致
        interval = 0.04  # 发送音频间隔(单位:s)
        
        # 发送音频
        loop = (len(audio_data) - 1) // frameSize + 1
        for i in range(loop):
            start = i * frameSize
            audioLen = min(len(audio_data) - start, frameSize)
            chunk = audio_data[start:start + audioLen]
            
            # 设置帧状态
            if i == 0:
                request["header"]["status"] = 0  # 第一帧
            elif i == loop - 1:
                request["header"]["status"] = 2  # 最后一帧
            else:
                request["header"]["status"] = 1  # 中间帧
            
            # 更新音频数据
            request["payload"]["audio"]["audio"] = base64.b64encode(chunk).decode('utf-8')
            
            # 发送数据
            ws.send(json.dumps(request))
            
            # 模拟音频的间隔
            if i < loop - 1:  # 不是最后一帧音频
                time.sleep(interval)
    
    def detect_language(self):
        """执行语种识别"""
        try:
            # 创建WebSocket URL
            url = self._create_url()
            print(f"连接到识别服务: {url}")
            
            # 创建websocket连接
            ws = websocket.WebSocketApp(url,
                                      on_message=self._on_message,
                                      on_error=self._on_error,
                                      on_close=self._on_close)
            ws.on_open = self._on_open
            
            # 运行websocket连接，禁用SSL证书验证
            ws.run_forever(sslopt={"cert_reqs": 0, "check_hostname": False})
            
            # 返回识别结果
            return {
                'success': True,
                'detected_language': self.detected_language,
                'text': ''.join(self.results)
            }
        except Exception as e:
            print(f"识别过程中出错: {e}")
            return {
                'error': f'识别失败: {str(e)}'
            }


@language_detection_bp.route('/api/detect_language', methods=['POST'])
def detect_language():
    """处理语种识别请求"""
    try:
        # 检查是否有文件上传
        if 'audio' not in request.files:
            return jsonify({'error': '没有上传音频文件'}), 400
            
        audio_file = request.files['audio']
        if audio_file.filename == '':
            return jsonify({'error': '没有选择音频文件'}), 400
        
        # 保存上传的文件
        temp_dir = tempfile.mkdtemp()
        file_path = os.path.join(temp_dir, audio_file.filename)
        audio_file.save(file_path)
        
        # 使用WebSocket方式进行语种识别
        detection = WebSocketLanguageDetection(file_path)
        result = detection.detect_language()
        
        # 清理临时文件
        try:
            os.remove(file_path)
            os.rmdir(temp_dir)
        except:
            pass
            
        if 'error' in result:
            return jsonify({'error': result['error']}), 500
            
        return jsonify(result)
            
    except Exception as e:
        print(f"识别处理错误: {e}")
        return jsonify({'error': f'处理请求时出错: {str(e)}'}), 500