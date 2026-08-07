#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
录音文件转写

同时支持两套讯飞接口：
- 标准版本（RAASR，raasr.xfyun.cn/v2/api）：appId + secret_key，signa=base64(HMAC-SHA1(md5(appid+ts)))。
  参考 doc/在线/录音文件转写/标准版本/lfasr_new_python_demo/Ifasr_new.py。
- 大模型版本（office-api-ist-dx.iflyaisol.com）：appId + accessKeyId + accessKeySecret，
  对排序后的参数做 url encode 生成 baseString，HMAC-SHA1 + base64 后放在 header。
  参考 doc/在线/录音文件转写/大模型版本/Ifasr.py。

两套结果结构一致（lattice → json_1best → st.rt.ws.cw.w），共用句子解析逻辑，
统一以 NDJSON 流式返回 info/interim/final/done/error 事件。
"""

import base64
import datetime
import hashlib
import hmac
import json
import os
import random
import string
import tempfile
import time
from urllib.parse import quote, urlencode

import requests
from flask import Blueprint, Response, jsonify, render_template, request

try:
    from audio_converter import AudioConverter
except ImportError:  # 包模式
    from ..audio_converter import AudioConverter

try:
    from online.voiceprint_params import normalize_feature_ids
except ImportError:  # 包模式
    from .voiceprint_params import normalize_feature_ids

file_transcription_bp = Blueprint('file_transcription', __name__)


# 标准版本（RAASR）
LFASR_HOST = 'https://raasr.xfyun.cn/v2/api'
API_UPLOAD = '/upload'
API_GET_RESULT = '/getResult'

# 大模型版本（讯飞听见 office-api）
LFASR_LLM_HOST = 'https://office-api-ist-dx.iflyaisol.com'
API_LLM_UPLOAD = '/v2/upload'
API_LLM_GET_RESULT = '/v2/getResult'


def _sign(appid: str, secret_key: str, ts: str) -> str:
    m2 = hashlib.md5()
    m2.update((appid + ts).encode('utf-8'))
    md5_hex = m2.hexdigest().encode('utf-8')
    signa = hmac.new(secret_key.encode('utf-8'), md5_hex, hashlib.sha1).digest()
    return base64.b64encode(signa).decode('utf-8')


def _llm_local_time_with_tz() -> str:
    """生成带时区偏移的本地时间：yyyy-MM-dd'T'HH:mm:ss±HHmm。"""
    local_now = datetime.datetime.now()
    tz_offset = local_now.astimezone().strftime('%z')
    return f"{local_now.strftime('%Y-%m-%dT%H:%M:%S')}{tz_offset}"


def _llm_signature(access_key_secret: str, params: dict) -> str:
    """对排序后的参数做 url encode 生成 baseString，再 HMAC-SHA1 + base64。"""
    sign_params = {k: v for k, v in params.items() if k != 'signature'}
    sorted_params = sorted(sign_params.items(), key=lambda x: x[0])
    base_parts = []
    for k, v in sorted_params:
        if v is not None and str(v).strip() != '':
            base_parts.append(f"{quote(k, safe='')}={quote(str(v), safe='')}")
    base_string = '&'.join(base_parts)
    digest = hmac.new(access_key_secret.encode('utf-8'), base_string.encode('utf-8'), hashlib.sha1).digest()
    return base64.b64encode(digest).decode('utf-8')


def _build_llm_url(api: str, params: dict) -> str:
    encoded = '&'.join(f"{quote(k, safe='')}={quote(str(v), safe='')}" for k, v in params.items())
    return f"{LFASR_LLM_HOST}{api}?{encoded}"


def _llm_speaker_params(form) -> dict:
    role_type = str(form.get('role_type') or form.get('roleType') or '0')
    if role_type not in ('0', '1', '3'):
        raise ValueError('roleType 只能为 0、1 或 3')

    role_num = str(form.get('role_num') or form.get('roleNum') or '0')
    try:
        role_num_value = int(role_num)
    except ValueError as exc:
        raise ValueError('roleNum 必须是 0 到 10 的整数') from exc
    if role_num_value < 0 or role_num_value > 10:
        raise ValueError('roleNum 必须是 0 到 10 的整数')

    feature_ids = normalize_feature_ids(form.get('feature_ids') or form.get('featureIds'))
    if feature_ids:
        role_type = '3'
    if role_type == '3' and not feature_ids:
        raise ValueError('声纹角色分离需要至少选择一个声纹 ID')

    params = {'roleType': role_type}
    if role_type != '0':
        params['roleNum'] = str(role_num_value)
    if feature_ids:
        params['featureIds'] = feature_ids
    return params


def _audio_duration_ms(file_path: str) -> int:
    """获取音频时长（毫秒）。失败时回退到一个保守默认值。"""
    try:
        info = AudioConverter.get_audio_info(file_path)
        seconds = info.get('duration_seconds')
        if seconds and seconds > 0:
            return int(round(seconds * 1000))
    except Exception:
        pass
    return 60000


@file_transcription_bp.route('/file_transcription')
def page():
    from config import ui_config
    return render_template('online/file_transcription.html',
                         show_global_api_config=ui_config.SHOW_GLOBAL_API_CONFIG)


@file_transcription_bp.route('/file_transcription/standard')
def page_standard():
    from config import ui_config
    return render_template('online/file_transcription_standard.html',
                         show_global_api_config=ui_config.SHOW_GLOBAL_API_CONFIG)


@file_transcription_bp.route('/file_transcription/llm')
def page_llm():
    from config import ui_config
    return render_template('online/file_transcription_llm.html',
                         show_global_api_config=ui_config.SHOW_GLOBAL_API_CONFIG)


def _extract_sentences_from_result_obj(obj):
    """尽可能从RAASR结果对象中解析出句子列表。"""
    sentences = []

    def extract_ws_list(ws_list):
        sentence = ''
        for seg in ws_list:
            if 'cw' in seg and seg['cw']:
                sentence += seg['cw'][0].get('w', '')
        return sentence

    # 结构一：lattice -> [{ json_1best: json-string or obj }]
    if isinstance(obj, dict) and 'lattice' in obj:
        for item in obj.get('lattice', []):
            j = item.get('json_1best')
            if isinstance(j, str):
                try:
                    j = json.loads(j)
                except Exception:
                    j = None
            if j and isinstance(j, dict):
                st = j.get('st', {})
                rt = st.get('rt', [])
                for rt_item in rt:
                    if 'ws' in rt_item:
                        text = extract_ws_list(rt_item['ws'])
                        if text:
                            sentences.append(text)

    # 结构二：直接包含 ws
    if isinstance(obj, dict) and 'ws' in obj and isinstance(obj['ws'], list):
        text = extract_ws_list(obj['ws'])
        if text:
            sentences.append(text)

    return sentences


@file_transcription_bp.route('/api/file_transcribe', methods=['POST'])
def file_transcribe():
    if 'audio' not in request.files:
        return jsonify({'error': '没有上传音频文件'}), 400

    audio_file = request.files['audio']
    if audio_file.filename == '':
        return jsonify({'error': '没有选择文件'}), 400

    # 优先使用表单参数，其次使用环境变量
    appid = request.form.get('appid') or os.getenv('LFASR_APPID', '')
    secret_key = request.form.get('secret_key') or request.form.get('api_key') or os.getenv('LFASR_SECRET_KEY', '')
    if not appid or not secret_key:
        return jsonify({'error': '缺少鉴权信息（appid 或 secret_key）'}), 400

    # 将文件保存到临时路径
    suffix = os.path.splitext(audio_file.filename or '')[1]
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        audio_file.save(tmp.name)
        file_path = tmp.name

    def generate():
        ts = str(int(time.time()))
        signa = _sign(appid, secret_key, ts)

        try:
            file_size = os.path.getsize(file_path)
            file_name = os.path.basename(file_path)
            params = {
                'appId': appid,
                'signa': signa,
                'ts': ts,
                'fileSize': file_size,
                'fileName': file_name,
                'duration': '200'
            }
            # 发送开始事件
            yield json.dumps({'event': 'info', 'message': 'uploading', 'file': file_name}, ensure_ascii=False) + "\n"

            with open(file_path, 'rb') as f:
                data = f.read()

            # 上传
            upload_url = f"{LFASR_HOST}{API_UPLOAD}?{urlencode(params)}"
            resp = requests.post(upload_url, headers={'Content-type': 'application/json'}, data=data, timeout=60)
            upload_json = resp.json()
            yield json.dumps({'event': 'info', 'message': 'uploaded', 'response': upload_json}, ensure_ascii=False) + "\n"

            if upload_json.get('ok') not in (0, None) and not upload_json.get('content'):
                yield json.dumps({'event': 'error', 'message': 'upload_failed'}, ensure_ascii=False) + "\n"
                return

            order_id = upload_json.get('content', {}).get('orderId')
            if not order_id:
                yield json.dumps({'event': 'error', 'message': 'no_order_id'}, ensure_ascii=False) + "\n"
                return

            # 轮询结果
            poll_params = {
                'appId': appid,
                'signa': signa,
                'ts': ts,
                'orderId': order_id,
                'resultType': 'transfer,predict'
            }
            yield json.dumps({'event': 'info', 'message': 'polling', 'orderId': order_id}, ensure_ascii=False) + "\n"

            status = 3
            emitted_count = 0  # 已作为 final 输出的句子数，避免收尾时重复输出
            last_sentences = []
            last_tail = ''
            while status == 3:
                query_url = f"{LFASR_HOST}{API_GET_RESULT}?{urlencode(poll_params)}"
                r = requests.post(query_url, headers={'Content-type': 'application/json'}, timeout=30)
                result_json = r.json()

                # 尝试解析当前可见的句子
                content = result_json.get('content', {})
                order_info = content.get('orderInfo', {})
                status = order_info.get('status', 3)

                # 尝试从 orderResult 或 result 中解析句子
                parsed_obj = content.get('orderResult') or content.get('result')
                sentences_now = []
                if parsed_obj:
                    try:
                        parsed_obj = json.loads(parsed_obj) if isinstance(parsed_obj, str) else parsed_obj
                    except Exception:
                        parsed_obj = None
                    if parsed_obj:
                        sentences_now = _extract_sentences_from_result_obj(parsed_obj)

                # 增量输出：
                # 1) 新增的句子作为最终结果输出
                for idx in range(emitted_count, len(sentences_now)):
                    final_sentence = sentences_now[idx]
                    if final_sentence:
                        yield json.dumps({'event': 'final', 'text': final_sentence}, ensure_ascii=False) + "\n"
                emitted_count = max(emitted_count, len(sentences_now))

                # 2) 对当前最后一句做临时展示（仅在处理中）
                if status == 3 and sentences_now:
                    tail = sentences_now[-1]
                    if tail and tail != last_tail:
                        last_tail = tail
                        yield json.dumps({'event': 'interim', 'text': tail}, ensure_ascii=False) + "\n"

                last_sentences = sentences_now or last_sentences

                if status == 4:
                    break
                time.sleep(2)

            # 收尾：输出尚未作为 final 发送过的剩余句子（按序号补齐，不重复已发送的）
            for idx in range(emitted_count, len(last_sentences)):
                s = last_sentences[idx]
                if s:
                    yield json.dumps({'event': 'final', 'text': s}, ensure_ascii=False) + "\n"

            yield json.dumps({'event': 'done'}, ensure_ascii=False) + "\n"

        except Exception as e:
            yield json.dumps({'event': 'error', 'message': str(e)}, ensure_ascii=False) + "\n"
        finally:
            try:
                os.unlink(file_path)
            except Exception:
                pass

    return Response(generate(), mimetype='text/plain; charset=utf-8')


@file_transcription_bp.route('/api/file_transcribe_llm', methods=['POST'])
def file_transcribe_llm():
    """大模型版本录音文件转写（office-api）。"""
    if 'audio' not in request.files:
        return jsonify({'error': '没有上传音频文件'}), 400

    audio_file = request.files['audio']
    if audio_file.filename == '':
        return jsonify({'error': '没有选择文件'}), 400

    # 鉴权：页面参数优先，其次大模型专用环境变量
    appid = request.form.get('appid') or os.getenv('LFASR_LLM_APP_ID', '')
    access_key_id = request.form.get('access_key_id') or os.getenv('LFASR_LLM_ACCESS_KEY_ID', '')
    access_key_secret = request.form.get('access_key_secret') or os.getenv('LFASR_LLM_ACCESS_KEY_SECRET', '')
    if not appid or not access_key_id or not access_key_secret:
        return jsonify({'error': '缺少鉴权信息（appId、accessKeyId 或 accessKeySecret）'}), 400

    language = request.form.get('language') or 'autodialect'
    try:
        speaker_params = _llm_speaker_params(request.form)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(audio_file.filename)[1]) as tmp:
        audio_file.save(tmp.name)
        file_path = tmp.name
    original_name = audio_file.filename

    def generate():
        signature_random = ''.join(random.choices(string.ascii_letters + string.digits, k=16))
        try:
            file_size = os.path.getsize(file_path)
            duration_ms = _audio_duration_ms(file_path)

            yield json.dumps({'event': 'info', 'message': 'uploading', 'file': original_name, 'duration': duration_ms}, ensure_ascii=False) + "\n"

            # 上传
            upload_params = {
                'appId': appid,
                'accessKeyId': access_key_id,
                'dateTime': _llm_local_time_with_tz(),
                'signatureRandom': signature_random,
                'fileSize': str(file_size),
                'fileName': original_name,
                'language': language,
                'duration': str(duration_ms),
                **speaker_params,
            }
            upload_signature = _llm_signature(access_key_secret, upload_params)
            upload_url = _build_llm_url(API_LLM_UPLOAD, upload_params)
            with open(file_path, 'rb') as f:
                data = f.read()
            resp = requests.post(
                upload_url,
                headers={'Content-Type': 'application/octet-stream', 'signature': upload_signature},
                data=data,
                timeout=60,
            )
            upload_json = resp.json()
            yield json.dumps({'event': 'info', 'message': 'uploaded', 'response': upload_json}, ensure_ascii=False) + "\n"

            if upload_json.get('code') != '000000':
                yield json.dumps({'event': 'error', 'message': f"upload_failed: {upload_json.get('descInfo', '未知错误')}"}, ensure_ascii=False) + "\n"
                return

            order_id = upload_json.get('content', {}).get('orderId')
            if not order_id:
                yield json.dumps({'event': 'error', 'message': 'no_order_id'}, ensure_ascii=False) + "\n"
                return

            yield json.dumps({'event': 'info', 'message': 'polling', 'orderId': order_id}, ensure_ascii=False) + "\n"

            status = 3
            emitted_count = 0
            last_sentences = []
            last_tail = ''
            while status == 3:
                query_params = {
                    'appId': appid,
                    'accessKeyId': access_key_id,
                    'dateTime': _llm_local_time_with_tz(),
                    'ts': str(int(time.time())),
                    'orderId': order_id,
                    'signatureRandom': signature_random,
                }
                query_signature = _llm_signature(access_key_secret, query_params)
                query_url = _build_llm_url(API_LLM_GET_RESULT, query_params)
                r = requests.post(
                    query_url,
                    headers={'Content-Type': 'application/json', 'signature': query_signature},
                    data=json.dumps({}),
                    timeout=30,
                )
                result_json = r.json()

                if result_json.get('code') != '000000':
                    yield json.dumps({'event': 'error', 'message': f"query_failed: {result_json.get('descInfo', '未知错误')}"}, ensure_ascii=False) + "\n"
                    return

                content = result_json.get('content', {})
                order_info = content.get('orderInfo', {})
                status = order_info.get('status', 3)

                parsed_obj = content.get('orderResult') or content.get('result')
                sentences_now = []
                if parsed_obj:
                    try:
                        parsed_obj = json.loads(parsed_obj) if isinstance(parsed_obj, str) else parsed_obj
                    except Exception:
                        parsed_obj = None
                    if parsed_obj:
                        sentences_now = _extract_sentences_from_result_obj(parsed_obj)

                for idx in range(emitted_count, len(sentences_now)):
                    final_sentence = sentences_now[idx]
                    if final_sentence:
                        yield json.dumps({'event': 'final', 'text': final_sentence}, ensure_ascii=False) + "\n"
                emitted_count = max(emitted_count, len(sentences_now))

                if status == 3 and sentences_now:
                    tail = sentences_now[-1]
                    if tail and tail != last_tail:
                        last_tail = tail
                        yield json.dumps({'event': 'interim', 'text': tail}, ensure_ascii=False) + "\n"

                last_sentences = sentences_now or last_sentences

                if status == 4:
                    break
                if status not in (3, 4):
                    yield json.dumps({'event': 'error', 'message': f'transcribe_status_{status}'}, ensure_ascii=False) + "\n"
                    return
                time.sleep(3)

            for idx in range(emitted_count, len(last_sentences)):
                s = last_sentences[idx]
                if s:
                    yield json.dumps({'event': 'final', 'text': s}, ensure_ascii=False) + "\n"

            yield json.dumps({'event': 'done'}, ensure_ascii=False) + "\n"

        except Exception as e:
            yield json.dumps({'event': 'error', 'message': str(e)}, ensure_ascii=False) + "\n"
        finally:
            try:
                os.unlink(file_path)
            except Exception:
                pass

    return Response(generate(), mimetype='text/plain; charset=utf-8')
