# -*- coding: utf-8 -*-

"""Voiceprint workflow backed by the iFlytek ISV WebAPI."""

import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import urlencode

import requests
from flask import Blueprint, jsonify, render_template, request


voiceprint_bp = Blueprint('voiceprint', __name__)

ISV_URL = 'https://api.xf-yun.com/v1/private/s782b4996'
ISV_HOST = 'api.xf-yun.com'
ISV_PATH = '/v1/private/s782b4996'
ISV_SERVICE = 's782b4996'
MAX_OPUS_BYTES = 4 * 1024 * 1024
ID_PATTERN = re.compile(r'^[A-Za-z0-9_]{1,32}$')

ISV_ACTIONS = {
    'createGroup': 'createGroupRes',
    'createFeature': 'createFeatureRes',
    'updateFeature': 'updateFeatureRes',
    'queryFeatureList': 'queryFeatureListRes',
    'searchScoreFea': 'searchScoreFeaRes',
    'searchFea': 'searchFeaRes',
    'deleteFeature': 'deleteFeatureRes',
    'deleteGroup': 'deleteGroupRes',
}


class VoiceprintError(Exception):
    def __init__(self, message, status_code=400, *, code=None, sid=None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.sid = sid


def _credentials():
    app_id = os.getenv('VOICEPRINT_APP_ID', '').strip()
    api_key = os.getenv('VOICEPRINT_API_KEY', '').strip()
    api_secret = os.getenv('VOICEPRINT_API_SECRET', '').strip()
    if not app_id or not api_key or not api_secret:
        raise VoiceprintError(
            '服务端缺少 VOICEPRINT_APP_ID、VOICEPRINT_API_KEY 或 VOICEPRINT_API_SECRET',
            503,
        )
    return app_id, api_key, api_secret


def build_isv_auth_url(api_key: str, api_secret: str, date: str | None = None) -> str:
    request_date = date or format_datetime(datetime.now(timezone.utc), usegmt=True)
    signature_origin = (
        f'host: {ISV_HOST}\n'
        f'date: {request_date}\n'
        f'POST {ISV_PATH} HTTP/1.1'
    )
    signature = base64.b64encode(hmac.new(
        api_secret.encode('utf-8'),
        signature_origin.encode('utf-8'),
        hashlib.sha256,
    ).digest()).decode('utf-8')
    authorization_origin = (
        f'api_key="{api_key}", algorithm="hmac-sha256", '
        f'headers="host date request-line", signature="{signature}"'
    )
    authorization = base64.b64encode(authorization_origin.encode('utf-8')).decode('utf-8')
    return f'{ISV_URL}?{urlencode({"authorization": authorization, "host": ISV_HOST, "date": request_date})}'


def _result_spec(action: str) -> dict:
    return {
        ISV_ACTIONS[action]: {
            'encoding': 'utf8',
            'compress': 'raw',
            'format': 'json',
        }
    }


def build_isv_body(
    action: str,
    app_id: str,
    params: dict,
    lame_audio: bytes | None = None,
) -> dict:
    if action not in ISV_ACTIONS:
        raise ValueError(f'不支持的声纹操作: {action}')

    service_params = {'func': action}
    group_id = params.get('group_id')
    feature_id = params.get('feature_id')
    if group_id:
        service_params['groupId'] = group_id

    if action == 'createGroup':
        service_params['groupName'] = params.get('group_name', '')
        service_params['groupInfo'] = params.get('group_info', '')
    elif action in {'createFeature', 'updateFeature', 'deleteFeature'}:
        service_params['featureId'] = feature_id
        if action != 'deleteFeature':
            service_params['featureInfo'] = params.get('feature_info', '')
        if action == 'updateFeature':
            service_params['cover'] = bool(params.get('cover', True))
    elif action == 'searchScoreFea':
        service_params['dstFeatureId'] = feature_id
    elif action == 'searchFea':
        service_params['topK'] = int(params.get('top_k', 1))

    service_params.update(_result_spec(action))
    body = {
        'header': {'app_id': app_id, 'status': 3},
        'parameter': {ISV_SERVICE: service_params},
    }
    if action in {'createFeature', 'updateFeature', 'searchScoreFea', 'searchFea'}:
        if lame_audio is None:
            raise ValueError(f'{action} 缺少 LAME 音频')
        body['payload'] = {
            'resource': {
                'encoding': 'lame',
                'sample_rate': 16000,
                'channels': 1,
                'bit_depth': 16,
                'status': 3,
                'audio': base64.b64encode(lame_audio).decode('ascii'),
            }
        }
    return body


def parse_isv_response(payload: dict, action: str) -> dict:
    if not isinstance(payload, dict):
        raise VoiceprintError('声纹服务返回了无效 JSON', 502)
    header = payload.get('header') or {}
    sid = header.get('sid')
    code = header.get('code')
    if code not in (0, '0'):
        raise VoiceprintError(
            header.get('message') or '声纹服务调用失败',
            502,
            code=code,
            sid=sid,
        )

    response_key = ISV_ACTIONS.get(action)
    encoded = ((payload.get('payload') or {}).get(response_key) or {}).get('text')
    if not encoded:
        raise VoiceprintError('声纹服务响应缺少业务结果', 502, sid=sid)
    try:
        data = json.loads(base64.b64decode(encoded).decode('utf-8'))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VoiceprintError('声纹服务业务结果无法解析', 502, sid=sid) from exc

    business_code = data.get('code') if isinstance(data, dict) else None
    if business_code not in (None, 0, '0', '000000'):
        message = data.get('desc') or data.get('message') or data.get('msg') or '声纹业务处理失败'
        raise VoiceprintError(message, 400, code=business_code, sid=sid)
    return {'sid': sid, 'message': header.get('message', ''), 'data': data}


def _call_isv(action: str, params: dict, lame_audio: bytes | None = None) -> dict:
    app_id, api_key, api_secret = _credentials()
    try:
        response = requests.post(
            build_isv_auth_url(api_key, api_secret),
            json=build_isv_body(action, app_id, params, lame_audio),
            headers={'Content-Type': 'application/json', 'Host': ISV_HOST, 'appid': app_id},
            timeout=float(os.getenv('VOICEPRINT_TIMEOUT_SECONDS', '60')),
        )
    except requests.RequestException as exc:
        raise VoiceprintError(f'声纹服务网络请求失败: {exc}', 502) from exc
    try:
        payload = response.json()
    except ValueError as exc:
        raise VoiceprintError(f'声纹服务返回了非 JSON 数据: {response.text[:200]}', 502) from exc
    try:
        response.raise_for_status()
    except requests.RequestException as exc:
        header = payload.get('header') if isinstance(payload, dict) else None
        if isinstance(header, dict) and header.get('code') not in (None, 0, '0'):
            return parse_isv_response(payload, action)
        raise VoiceprintError(f'声纹服务网络请求失败: {response.text[:240]}', 502) from exc
    return parse_isv_response(payload, action)


def _validate_id(value: str, label: str) -> str:
    normalized = str(value or '').strip()
    if not ID_PATTERN.fullmatch(normalized):
        raise VoiceprintError(f'{label} 仅支持 1-32 位字母、数字或下划线')
    return normalized


def _parse_msc_opus_frames(opus_bytes: bytes) -> list[bytes]:
    if not opus_bytes:
        raise ValueError('Opus 音频为空')
    frames = []
    offset = 0
    total = len(opus_bytes)
    while offset < total:
        if total - offset < 2:
            raise ValueError('Opus 双字节帧头不完整')
        packet_length = int.from_bytes(opus_bytes[offset:offset + 2], 'little')
        offset += 2
        if packet_length <= 0 or packet_length > 1275:
            raise ValueError(f'Opus 帧长度非法: {packet_length}')
        if total - offset < packet_length:
            raise ValueError('Opus 音频帧不完整')
        frames.append(opus_bytes[offset:offset + packet_length])
        offset += packet_length
    return frames


def decode_msc_opus(opus_bytes: bytes) -> bytes:
    try:
        import opuslib
    except ImportError as exc:
        raise VoiceprintError('服务端缺少 opuslib，无法解码客户端 Opus 音频', 503) from exc

    decoder = opuslib.Decoder(16000, 1)
    pcm_frames = []
    try:
        for packet in _parse_msc_opus_frames(opus_bytes):
            pcm_frames.append(decoder.decode(packet, 320, False))
    except VoiceprintError:
        raise
    except Exception as exc:
        raise VoiceprintError(f'Opus 音频解码失败: {exc}') from exc
    return b''.join(pcm_frames)


def encode_lame(pcm_bytes: bytes) -> bytes:
    if not pcm_bytes:
        raise VoiceprintError('解码后的 PCM 音频为空')
    command = [
        os.getenv('FFMPEG_BIN', 'ffmpeg'),
        '-hide_banner', '-loglevel', 'error',
        '-f', 's16le', '-ar', '16000', '-ac', '1', '-i', 'pipe:0',
        '-map_metadata', '-1', '-c:a', 'libmp3lame', '-b:a', '24k',
        '-f', 'mp3', 'pipe:1',
    ]
    try:
        result = subprocess.run(
            command,
            input=pcm_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            timeout=30,
        )
    except FileNotFoundError as exc:
        raise VoiceprintError('服务端未安装 FFmpeg，无法生成 LAME/MP3 音频', 503) from exc
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        stderr = getattr(exc, 'stderr', b'').decode('utf-8', errors='replace')[:240]
        raise VoiceprintError(f'LAME/MP3 编码失败: {stderr or exc}') from exc
    if not result.stdout:
        raise VoiceprintError('LAME/MP3 编码结果为空')
    return result.stdout


def _prepare_isv_audio(audio_file) -> tuple[bytes, dict]:
    opus_bytes = audio_file.read(MAX_OPUS_BYTES + 1)
    if len(opus_bytes) > MAX_OPUS_BYTES:
        raise VoiceprintError('Opus 音频不能超过 4 MB')

    decode_started = time.perf_counter()
    pcm_bytes = decode_msc_opus(opus_bytes)
    decode_ms = (time.perf_counter() - decode_started) * 1000

    encode_started = time.perf_counter()
    lame_bytes = encode_lame(pcm_bytes)
    encode_ms = (time.perf_counter() - encode_started) * 1000
    return lame_bytes, {
        'opus_bytes': len(opus_bytes),
        'pcm_bytes': len(pcm_bytes),
        'lame_bytes': len(lame_bytes),
        'decode_ms': round(decode_ms, 2),
        'lame_encode_ms': round(encode_ms, 2),
    }


def _parse_client_metrics() -> dict:
    raw = request.form.get('client_metrics', '')
    if not raw:
        return {}
    try:
        metrics = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise VoiceprintError('client_metrics 必须是 JSON') from exc
    if not isinstance(metrics, dict):
        raise VoiceprintError('client_metrics 必须是对象')
    allowed = {'encode_ms', 'source_bytes', 'duration_ms', 'frame_count'}
    return {key: metrics[key] for key in allowed if key in metrics}


def _require_audio():
    audio = request.files.get('audio')
    if not audio or not audio.filename:
        raise VoiceprintError('请选择或录制声纹音频')
    return audio


def _audio_operation(action: str, params: dict) -> dict:
    total_started = time.perf_counter()
    client_metrics = _parse_client_metrics()
    lame_audio, server_metrics = _prepare_isv_audio(_require_audio())
    lame_base64 = base64.b64encode(lame_audio).decode('ascii')
    if len(lame_base64) > 4 * 1024 * 1024:
        raise VoiceprintError('LAME/MP3 音频 Base64 编码后不能超过 4 MB')
    isv_started = time.perf_counter()
    result = _call_isv(action, params, lame_audio=lame_audio)
    server_metrics['isv_ms'] = round((time.perf_counter() - isv_started) * 1000, 2)
    server_metrics['total_ms'] = round((time.perf_counter() - total_started) * 1000, 2)
    source_bytes = client_metrics.get('source_bytes')
    if isinstance(source_bytes, (int, float)) and source_bytes > 0:
        server_metrics['upload_reduction_percent'] = round(
            (1 - server_metrics['opus_bytes'] / source_bytes) * 100,
            1,
        )
    result['metrics'] = {'client': client_metrics, 'server': server_metrics}
    result['artifacts'] = {'lame_base64': lame_base64, 'mime_type': 'audio/mpeg'}
    return result


def _normalize_features(data) -> list[dict]:
    if isinstance(data, list):
        features = data
    elif isinstance(data, dict):
        features = data.get('featureList') or data.get('feature_list') or []
    else:
        features = []
    normalized = []
    for item in features if isinstance(features, list) else []:
        if not isinstance(item, dict):
            continue
        feature_id = item.get('featureId') or item.get('feature_id')
        if not feature_id:
            continue
        normalized.append({
            'feature_id': feature_id,
            'feature_info': item.get('featureInfo') or item.get('feature_info') or '',
        })
    return normalized


@voiceprint_bp.errorhandler(VoiceprintError)
def _handle_voiceprint_error(error):
    payload = {'error': str(error)}
    if error.code is not None:
        payload['code'] = error.code
    if error.sid:
        payload['sid'] = error.sid
    return jsonify(payload), error.status_code


@voiceprint_bp.errorhandler(ValueError)
def _handle_value_error(error):
    return jsonify({'error': str(error)}), 400


@voiceprint_bp.route('/voiceprint')
def voiceprint_page():
    return render_template('online/voiceprint.html')


@voiceprint_bp.route('/api/voiceprint/groups', methods=['POST'])
def create_group():
    source = request.get_json(silent=True) or {}
    group_id = _validate_id(source.get('group_id'), 'groupId')
    params = {
        'group_id': group_id,
        'group_name': str(source.get('group_name') or '').strip(),
        'group_info': str(source.get('group_info') or '').strip(),
    }
    result = _call_isv('createGroup', params)
    return jsonify({
        'group_id': result['data'].get('groupId') or group_id,
        'group_name': result['data'].get('groupName') or params['group_name'],
        'sid': result.get('sid'),
    })


@voiceprint_bp.route('/api/voiceprint/groups/<group_id>', methods=['DELETE'])
def delete_group(group_id):
    normalized = _validate_id(group_id, 'groupId')
    result = _call_isv('deleteGroup', {'group_id': normalized})
    return jsonify({'group_id': normalized, 'sid': result.get('sid'), 'data': result.get('data', {})})


@voiceprint_bp.route('/api/voiceprint/groups/<group_id>/features', methods=['GET'])
def query_features(group_id):
    normalized = _validate_id(group_id, 'groupId')
    result = _call_isv('queryFeatureList', {'group_id': normalized})
    return jsonify({
        'group_id': normalized,
        'features': _normalize_features(result.get('data', {})),
        'sid': result.get('sid'),
    })


@voiceprint_bp.route('/api/voiceprint/groups/<group_id>/features', methods=['POST'])
def create_feature(group_id):
    normalized_group = _validate_id(group_id, 'groupId')
    feature_id = _validate_id(request.form.get('feature_id'), 'featureId')
    params = {
        'group_id': normalized_group,
        'feature_id': feature_id,
        'feature_info': str(request.form.get('feature_info') or '').strip(),
    }
    result = _audio_operation('createFeature', params)
    return jsonify({
        'group_id': normalized_group,
        'feature_id': result['data'].get('featureId') or feature_id,
        'feature_info': params['feature_info'],
        'sid': result.get('sid'),
        'metrics': result['metrics'],
        'artifacts': result['artifacts'],
    })


@voiceprint_bp.route('/api/voiceprint/groups/<group_id>/features/<feature_id>', methods=['PUT'])
def update_feature(group_id, feature_id):
    normalized_group = _validate_id(group_id, 'groupId')
    normalized_feature = _validate_id(feature_id, 'featureId')
    params = {
        'group_id': normalized_group,
        'feature_id': normalized_feature,
        'feature_info': str(request.form.get('feature_info') or '').strip(),
        'cover': str(request.form.get('cover', 'true')).lower() not in {'false', '0', 'no'},
    }
    result = _audio_operation('updateFeature', params)
    return jsonify({
        'group_id': normalized_group,
        'feature_id': normalized_feature,
        'feature_info': params['feature_info'],
        'sid': result.get('sid'),
        'metrics': result['metrics'],
        'artifacts': result['artifacts'],
    })


@voiceprint_bp.route('/api/voiceprint/groups/<group_id>/features/<feature_id>', methods=['DELETE'])
def delete_feature(group_id, feature_id):
    normalized_group = _validate_id(group_id, 'groupId')
    normalized_feature = _validate_id(feature_id, 'featureId')
    result = _call_isv('deleteFeature', {
        'group_id': normalized_group,
        'feature_id': normalized_feature,
    })
    return jsonify({
        'group_id': normalized_group,
        'feature_id': normalized_feature,
        'sid': result.get('sid'),
        'data': result.get('data', {}),
    })


@voiceprint_bp.route('/api/voiceprint/groups/<group_id>/recognize', methods=['POST'])
def recognize(group_id):
    normalized_group = _validate_id(group_id, 'groupId')
    mode = str(request.form.get('mode') or 'verify').strip()
    if mode == 'verify':
        feature_id = _validate_id(request.form.get('feature_id'), 'featureId')
        action = 'searchScoreFea'
        params = {'group_id': normalized_group, 'feature_id': feature_id}
    elif mode == 'identify':
        try:
            top_k = int(request.form.get('top_k', 3))
        except ValueError as exc:
            raise VoiceprintError('topK 必须是 1-10 的整数') from exc
        if top_k < 1 or top_k > 10:
            raise VoiceprintError('topK 必须是 1-10 的整数')
        action = 'searchFea'
        params = {'group_id': normalized_group, 'top_k': top_k}
    else:
        raise VoiceprintError('识别模式仅支持 verify 或 identify')

    result = _audio_operation(action, params)
    score = result.get('data', {}).get('score')
    return jsonify({
        'group_id': normalized_group,
        'mode': mode,
        'result': result.get('data', {}),
        'passed': bool(isinstance(score, (int, float)) and score >= 0.6) if mode == 'verify' else None,
        'sid': result.get('sid'),
        'metrics': result['metrics'],
        'artifacts': result['artifacts'],
    })
