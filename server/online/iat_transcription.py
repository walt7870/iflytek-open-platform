# -*- coding: utf-8 -*-

"""
在线语音听写模块
整合标准听写、中英大模型听写、多语种大模型听写。
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import queue
import ssl
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from collections import deque
from time import mktime
from urllib.parse import urlencode, urlparse
from wsgiref.handlers import format_date_time

import websocket
from audio_converter import AudioConverter
from config import get_api_credentials, get_service_url
from dotenv import load_dotenv
from flask import Blueprint, Response, jsonify, request
from flask_socketio import emit

load_dotenv()

iat_bp = Blueprint('iat', __name__)
logger = logging.getLogger(__name__)


def _iat_log(message, *args):
    try:
        text = message % args if args else message
    except Exception:
        text = f"{message} {args}"
    print(text, flush=True)


STATUS_FIRST_FRAME = 0
STATUS_CONTINUE_FRAME = 1
STATUS_LAST_FRAME = 2


@dataclass(frozen=True)
class IatSpec:
    label: str
    protocol: str
    default_endpoint: str
    default_domain: str
    default_language: str
    default_accent: str
    default_eos: str
    default_result_format: str
    env_endpoint_key: str


IAT_SPECS = {
    'standard': IatSpec(
        label='语音听写标准版本',
        protocol='standard',
        default_endpoint=get_service_url('iat') or 'wss://ws-api.xfyun.cn/v2/iat',
        default_domain='iat',
        default_language='zh_cn',
        default_accent='mandarin',
        default_eos='2000',
        default_result_format='plain',
        env_endpoint_key='IAT_STANDARD_ENDPOINT',
    ),
    'zh_en_llm': IatSpec(
        label='中英大模型听写',
        protocol='llm',
        default_endpoint='ws://iat.xf-yun.com/v1',
        default_domain='slm',
        default_language='zh_cn',
        default_accent='mandarin',
        default_eos='6000',
        default_result_format='plain',
        env_endpoint_key='IAT_ZH_EN_LLM_ENDPOINT',
    ),
    'multi_llm': IatSpec(
        label='多语种大模型听写',
        protocol='llm',
        default_endpoint='wss://iat.cn-huabei-1.xf-yun.com/v1',
        default_domain='slm',
        default_language='mul_cn',
        default_accent='mandarin',
        default_eos='6000',
        default_result_format='json',
        env_endpoint_key='IAT_MULTI_LLM_ENDPOINT',
    ),
}


def _clean(value):
    if value is None:
        return ''
    return str(value).strip()


def _env_first(*names):
    for name in names:
        value = _clean(os.getenv(name))
        if value:
            return value
    return ''


def _credential_value(source, *keys):
    for key in keys:
        value = _clean(source.get(key))
        if value:
            return value
    return ''


def _default_credentials(iat_type='standard'):
    transcribe_creds = get_api_credentials('transcribe') or {}
    tts_creds = get_api_credentials('tts') or {}
    spark_creds = get_api_credentials('spark') or {}
    general = {
        'appid': _env_first('IAT_APPID', 'APP_ID'),
        'api_key': _env_first('IAT_APIKEY', 'IAT_API_KEY', 'API_KEY'),
        'api_secret': _env_first('IAT_APISECRET', 'IAT_API_SECRET', 'API_SECRET'),
    }

    if iat_type == 'standard':
        return {
            'appid': _env_first('IAT_STANDARD_APPID') or general['appid'] or _credential_value(transcribe_creds, 'appid') or _credential_value(spark_creds, 'app_id') or _credential_value(tts_creds, 'appid'),
            'api_key': _env_first('IAT_STANDARD_API_KEY', 'IAT_STANDARD_APIKEY') or general['api_key'] or _credential_value(transcribe_creds, 'key') or _credential_value(spark_creds, 'api_key') or _credential_value(tts_creds, 'key'),
            'api_secret': _env_first('IAT_STANDARD_API_SECRET', 'IAT_STANDARD_APISECRET') or general['api_secret'] or _credential_value(transcribe_creds, 'secret_key') or _credential_value(spark_creds, 'api_secret') or _credential_value(tts_creds, 'secret'),
        }

    prefix = 'IAT_ZH_EN_LLM' if iat_type == 'zh_en_llm' else 'IAT_MULTI_LLM'
    return {
        'appid': _env_first(f'{prefix}_APPID', f'{prefix}_APP_ID') or _credential_value(spark_creds, 'app_id') or general['appid'] or _credential_value(transcribe_creds, 'appid') or _credential_value(tts_creds, 'appid'),
        'api_key': _env_first(f'{prefix}_API_KEY', f'{prefix}_APIKEY') or _credential_value(spark_creds, 'api_key') or general['api_key'] or _credential_value(transcribe_creds, 'key') or _credential_value(tts_creds, 'key'),
        'api_secret': _env_first(f'{prefix}_API_SECRET', f'{prefix}_APISECRET') or _credential_value(spark_creds, 'api_secret') or general['api_secret'] or _credential_value(transcribe_creds, 'secret_key') or _credential_value(tts_creds, 'secret'),
    }


def _build_params(source):
    iat_type = _clean(source.get('iat_type')) or 'standard'
    if iat_type not in IAT_SPECS:
        iat_type = 'standard'

    spec = IAT_SPECS[iat_type]
    defaults = _default_credentials(iat_type)
    endpoint = _clean(source.get('endpoint')) or _env_first(spec.env_endpoint_key) or spec.default_endpoint

    hotwords = _clean(source.get('hotwords'))
    if hotwords:
        try:
            hotwords_data = json.loads(hotwords)
            if isinstance(hotwords_data, list):
                hotwords = '|'.join(_clean(word) for word in hotwords_data if _clean(word))
        except json.JSONDecodeError:
            hotwords = '|'.join(line for line in hotwords.replace('\r', '\n').split('\n') if _clean(line))

    dhw_encoding = _clean(source.get('dhw_encoding')).lower() or 'utf-8'
    if dhw_encoding not in ('utf-8', 'gb2312'):
        dhw_encoding = 'utf-8'
    dhw = _clean(source.get('dhw'))
    if dhw.lower().startswith('dhw='):
        dhw = dhw.split('=', 1)[1].strip()
    if dhw and ';' not in dhw:
        dhw = f'{dhw_encoding};{dhw}'

    is_zh_en_llm = iat_type == 'zh_en_llm'
    ltc = _clean(source.get('ltc'))
    if is_zh_en_llm and ltc not in ('', '1', '2', '3'):
        ltc = ''
    dwa = _clean(source.get('dwa'))
    if is_zh_en_llm and dwa not in ('', 'wpgs'):
        dwa = ''

    params = {
        'iat_type': iat_type,
        'appid': _clean(source.get('appid')) or defaults['appid'],
        'api_key': _clean(source.get('api_key')) or defaults['api_key'],
        'api_secret': _clean(source.get('api_secret')) or defaults['api_secret'],
        'endpoint': endpoint,
        # 中英大模型的服务标识是协议固定值，不能由页面或 API 调用覆盖。
        'domain': spec.default_domain if is_zh_en_llm else (_clean(source.get('domain')) or spec.default_domain),
        'language': spec.default_language if is_zh_en_llm else (_clean(source.get('language')) or spec.default_language),
        'accent': spec.default_accent if is_zh_en_llm else (_clean(source.get('accent')) or spec.default_accent),
        'eos': _clean(source.get('eos')) or _clean(source.get('vad_eos')) or spec.default_eos,
        'dwa': dwa,
        'result_format': _clean(source.get('result_format')) or spec.default_result_format,
        'ptt': _clean(source.get('ptt')),
        'pcm': _clean(source.get('pcm')),
        'ltc': ltc,
        'rlang': _clean(source.get('rlang')),
        'vinfo': _clean(source.get('vinfo')),
        'nunum': _clean(source.get('nunum')),
        'nbest': _clean(source.get('nbest')),
        'wbest': _clean(source.get('wbest')),
        'speex_size': _clean(source.get('speex_size')),
        'dhw': dhw,
        'dhw_encoding': dhw_encoding,
        'hotwords': hotwords,
        'replace_words': _clean(source.get('replaceWords')) or _clean(source.get('replace_words')),
        'global_replace': _clean(source.get('globalReplace')).lower() == 'true' or _clean(source.get('global_replace')) == '1',
        'res_id': _clean(source.get('res_id')),
        'ln': _clean(source.get('ln')),
        'client_session_id': _clean(source.get('client_session_id')),
    }
    return params


def _missing_credentials(params):
    missing = []
    if not params.get('appid'):
        missing.append('APPID')
    if not params.get('api_key'):
        missing.append('API Key')
    if not params.get('api_secret'):
        missing.append('API Secret')
    return missing


def _parse_vad(vad_eos):
    try:
        value = int(vad_eos)
        return max(1000, min(value, 60000))
    except (TypeError, ValueError):
        return 10000


def _parse_optional_int(value):
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _truthy_protocol_value(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes')
    return bool(value)


def _is_retryable_upstream_error(error):
    message = str(error or '').lower()
    fatal_markers = (
        'licc failed', '授权', '鉴权', 'param validate', '参数',
        '10005', '10006', '10010', '10110', '11200', '401', '403',
    )
    return not any(marker in message for marker in fatal_markers)


def _friendly_upstream_error(message, code=None):
    raw_message = _clean(message)
    lower_message = raw_message.lower()
    if 'licc failed' in lower_message:
        return (
            '授权校验失败（licc failed）：请确认当前 APPID/API Key/API Secret '
            '已在讯飞控制台开通对应的大模型听写能力，并与当前子页签能力匹配。'
        )
    if code not in (None, 0, '0'):
        return raw_message or f'请求错误：{code}'
    return raw_message or '上游服务返回异常'


class OnlineIatSession:
    """A single upstream IAT websocket session."""

    def __init__(self, params, socketio=None, room=None):
        self.params = params
        self.spec = IAT_SPECS[params['iat_type']]
        self.socketio = socketio
        self.room = room
        self.queue = queue.Queue()
        self.ws = None
        self.ws_thread = None
        self.connected = threading.Event()
        self.closed = threading.Event()
        self.send_lock = threading.Lock()
        self.started_audio = False
        self.closed_by_user = False
        self.segment_map = {}
        self.final_sentences = []
        self.fallback_sn = 0
        self.last_full_text = ''
        self.seq = 0
        self.audio_frame_count = 0
        self.audio_bytes_total = 0
        self.result_count = 0
        self.pending_audio = deque()
        self.pending_audio_bytes = 0

    def create_url(self):
        endpoint = self.params['endpoint']
        parsed = urlparse(endpoint)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError('Endpoint 必须是完整 WebSocket 地址')

        date = format_date_time(mktime(datetime.now().timetuple()))
        path = parsed.path or '/'
        default_port = (parsed.scheme == 'ws' and parsed.port == 80) or (parsed.scheme == 'wss' and parsed.port == 443)
        host = parsed.hostname or parsed.netloc
        if parsed.port and not default_port:
            host = f"{host}:{parsed.port}"
        signature_origin = f"host: {host}\n"
        signature_origin += f"date: {date}\n"
        signature_origin += f"GET {path} HTTP/1.1"
        signature_sha = hmac.new(
            self.params['api_secret'].encode('utf-8'),
            signature_origin.encode('utf-8'),
            digestmod=hashlib.sha256,
        ).digest()
        signature = base64.b64encode(signature_sha).decode('utf-8')
        authorization_origin = (
            'api_key="%s", algorithm="%s", headers="%s", signature="%s"'
            % (self.params['api_key'], 'hmac-sha256', 'host date request-line', signature)
        )
        authorization = base64.b64encode(authorization_origin.encode('utf-8')).decode('utf-8')
        auth_query = urlencode({'authorization': authorization, 'date': date, 'host': host})
        separator = '&' if parsed.query else '?'
        return endpoint + separator + auth_query

    def _publish(self, event_type, payload=None):
        payload = dict(payload or {})
        payload.setdefault('iat_type', self.params['iat_type'])
        if self.params.get('client_session_id'):
            payload.setdefault('client_session_id', self.params['client_session_id'])
        if not self.socketio:
            self.queue.put({'type': event_type, **payload})
        if self.socketio and self.room:
            event_map = {
                'connected': 'iat_connected',
                'raw': 'iat_raw',
                'result': 'iat_result',
                'error': 'iat_error',
                'stopped': 'iat_stopped',
                'disconnected': 'iat_disconnected',
            }
            event = event_map.get(event_type)
            if event:
                self.socketio.emit(event, payload, room=self.room)

    def _drop_active_session(self):
        if not self.room:
            return
        try:
            with active_iat_lock:
                if active_iat_sessions.get(self.room) is self:
                    active_iat_sessions.pop(self.room, None)
        except NameError:
            pass

    def _on_open(self, ws):
        self.connected.set()
        _iat_log(
            "[IAT] upstream connected type=%s endpoint=%s language=%s accent=%s room=%s",
            self.params['iat_type'],
            self.params['endpoint'],
            self.params['language'],
            self.params['accent'],
            self.room or '-',
        )
        self._publish('connected', {'iat_type': self.params['iat_type']})
        self._flush_pending_audio()

    def _on_message(self, ws, message):
        try:
            self._publish('raw', {'raw': message, 'iat_type': self.params['iat_type']})
            result = self._parse_result(message)
            result['iat_type'] = self.params['iat_type']
            self.result_count += 1
            _iat_log(
                "[IAT] upstream result type=%s count=%s text_len=%s full_len=%s final=%s sentence_final=%s",
                self.params['iat_type'],
                self.result_count,
                len(result.get('text') or ''),
                len(result.get('full_text') or ''),
                result.get('is_final'),
                result.get('is_sentence_final'),
            )
            self._publish('result', result)
            if result.get('is_final'):
                self._publish('stopped', {'iat_type': self.params['iat_type']})
                ws.close()
        except Exception as exc:
            self.closed.set()
            self._drop_active_session()
            if isinstance(exc, RuntimeError):
                _iat_log("[IAT] upstream business error type=%s error=%s", self.params['iat_type'], exc)
            else:
                _iat_log("[IAT] parse upstream message failed type=%s", self.params['iat_type'])
                _iat_log(traceback.format_exc())
            self._publish('error', {
                'error': str(exc),
                'iat_type': self.params['iat_type'],
                'retryable': _is_retryable_upstream_error(exc),
            })
            try:
                ws.close()
            except Exception:
                pass

    def _on_error(self, ws, error):
        if not self.closed_by_user:
            _iat_log("[IAT] upstream error type=%s error=%s", self.params['iat_type'], error)
            self._publish('error', {
                'error': str(error),
                'iat_type': self.params['iat_type'],
                'retryable': _is_retryable_upstream_error(error),
            })

    def _on_close(self, ws, close_status_code, close_msg):
        self.closed.set()
        _iat_log(
            "[IAT] upstream closed type=%s code=%s message=%s audio_frames=%s audio_bytes=%s results=%s",
            self.params['iat_type'],
            close_status_code,
            close_msg or '',
            self.audio_frame_count,
            self.audio_bytes_total,
            self.result_count,
        )
        self._publish('disconnected', {
            'iat_type': self.params['iat_type'],
            'code': close_status_code,
            'message': close_msg or '',
        })
        self._drop_active_session()

    def start(self):
        missing = _missing_credentials(self.params)
        if missing:
            raise ValueError('缺少鉴权参数：' + '、'.join(missing))

        ws_url = self.create_url()
        self.ws = websocket.WebSocketApp(
            ws_url,
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
        )
        self.ws_thread = threading.Thread(
            target=self.ws.run_forever,
            kwargs={'sslopt': {'cert_reqs': ssl.CERT_NONE}},
            daemon=True,
        )
        self.ws_thread.start()

    def wait_connected(self, timeout=10):
        return self.connected.wait(timeout)

    def send_audio(self, audio_bytes, sample_rate=16000, is_last=False):
        if not self.ws or not self.connected.is_set():
            if audio_bytes and not is_last and not self.closed.is_set():
                self._queue_pending_audio(audio_bytes, sample_rate)
                return True
            return False

        status = STATUS_LAST_FRAME if is_last else (
            STATUS_FIRST_FRAME if not self.started_audio else STATUS_CONTINUE_FRAME
        )
        if status != STATUS_LAST_FRAME:
            self.started_audio = True

        message = self._build_frame(status, audio_bytes or b'', sample_rate)
        try:
            with self.send_lock:
                self.ws.send(json.dumps(message, ensure_ascii=False))
        except websocket.WebSocketConnectionClosedException:
            self.closed.set()
            _iat_log("[IAT] send audio failed closed type=%s status=%s bytes=%s", self.params['iat_type'], status, len(audio_bytes or b''))
            return False
        self.audio_frame_count += 1
        self.audio_bytes_total += len(audio_bytes or b'')
        if status == STATUS_FIRST_FRAME or status == STATUS_LAST_FRAME or self.audio_frame_count % 50 == 0:
            _iat_log(
                "[IAT] send audio type=%s frame=%s status=%s bytes=%s total_bytes=%s",
                self.params['iat_type'],
                self.audio_frame_count,
                status,
                len(audio_bytes or b''),
                self.audio_bytes_total,
            )
        return True

    def _queue_pending_audio(self, audio_bytes, sample_rate):
        if len(self.pending_audio) >= 300:
            old_audio, _old_rate = self.pending_audio.popleft()
            self.pending_audio_bytes -= len(old_audio)
        copied_audio = bytes(audio_bytes)
        self.pending_audio.append((copied_audio, sample_rate))
        self.pending_audio_bytes += len(copied_audio)
        if len(self.pending_audio) == 1 or len(self.pending_audio) % 50 == 0:
            _iat_log(
                "[IAT] queue audio before upstream connected type=%s pending_frames=%s pending_bytes=%s",
                self.params['iat_type'],
                len(self.pending_audio),
                self.pending_audio_bytes,
            )

    def _flush_pending_audio(self):
        if not self.pending_audio:
            return
        frames = list(self.pending_audio)
        self.pending_audio.clear()
        pending_bytes = self.pending_audio_bytes
        self.pending_audio_bytes = 0
        _iat_log(
            "[IAT] flush pending audio type=%s frames=%s bytes=%s",
            self.params['iat_type'],
            len(frames),
            pending_bytes,
        )
        for audio_bytes, sample_rate in frames:
            if self.closed.is_set():
                break
            self.send_audio(audio_bytes, sample_rate=sample_rate)

    def close(self, send_last=True):
        self.closed_by_user = True
        try:
            if send_last and self.ws and self.connected.is_set() and not self.closed.is_set():
                self.send_audio(b'', is_last=True)
                time.sleep(0.1)
        except Exception:
            pass
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        self.pending_audio.clear()
        self.pending_audio_bytes = 0

    def finish_audio(self):
        if self.ws and self.connected.is_set() and not self.closed.is_set():
            self.send_audio(b'', is_last=True)
            return True
        return False

    def _build_frame(self, status, audio_bytes, sample_rate):
        audio = base64.b64encode(audio_bytes).decode('utf-8')
        if self.spec.protocol == 'standard':
            data = {
                'status': status,
                'format': f'audio/L16;rate={sample_rate}',
                'audio': audio,
                'encoding': 'raw',
            }
            if status == STATUS_FIRST_FRAME:
                business = {
                    'domain': self.params['domain'],
                    'language': self.params['language'],
                    'accent': self.params['accent'],
                    'vad_eos': _parse_vad(self.params['eos']),
                }
                optional_keys = ('dwa', 'ptt', 'pcm', 'ltc', 'rlang', 'vinfo', 'nunum', 'nbest', 'wbest', 'speex_size')
                integer_keys = {'ptt', 'pcm', 'ltc', 'vinfo', 'nunum', 'nbest', 'wbest', 'speex_size'}
                for key in optional_keys:
                    value = self.params.get(key)
                    if key in integer_keys:
                        value = _parse_optional_int(value)
                    if value not in (None, ''):
                        business[key] = value
                return {
                    'common': {'app_id': self.params['appid']},
                    'business': business,
                    'data': data,
                }
            return {'data': data}

        iat_params = {
            'domain': self.params['domain'],
            'language': self.params['language'],
            'accent': self.params['accent'],
            'eos': _parse_vad(self.params['eos']),
            'result': {
                'encoding': 'utf8',
                'compress': 'raw',
                'format': self.params['result_format'],
            },
        }
        if self.params['iat_type'] == 'zh_en_llm':
            ltc = _parse_optional_int(self.params.get('ltc'))
            if ltc is not None:
                iat_params['ltc'] = ltc
            for key in ('dwa', 'dhw'):
                if self.params.get(key):
                    iat_params[key] = self.params[key]
            vinfo = _parse_optional_int(self.params.get('vinfo'))
            if vinfo is not None:
                iat_params['vinfo'] = vinfo
        elif self.params['iat_type'] == 'multi_llm':
            for key in ('ln', 'dhw'):
                if self.params.get(key):
                    iat_params[key] = self.params[key]
            vinfo = _parse_optional_int(self.params.get('vinfo'))
            if vinfo is not None:
                iat_params['vinfo'] = vinfo
        if self.params.get('hotwords') and not iat_params.get('dhw'):
            iat_params['dhw'] = f"{self.params.get('dhw_encoding') or 'utf-8'};{self.params['hotwords']}"

        self.seq += 1
        frame = {
            'header': {
                'status': status,
                'app_id': self.params['appid'],
            },
            'payload': {
                'audio': {
                    'audio': audio,
                    'sample_rate': sample_rate,
                    'encoding': 'raw',
                    'channels': 1,
                    'bit_depth': 16,
                    'status': status,
                    'seq': self.seq,
                }
            },
        }
        if self.params.get('res_id'):
            frame['header']['res_id'] = self.params['res_id']
        frame['parameter'] = {'iat': iat_params}
        return frame

    def _parse_result(self, message):
        payload = json.loads(message)
        if self.spec.protocol == 'standard':
            code = payload.get('code')
            if code != 0:
                raise RuntimeError(_friendly_upstream_error(payload.get('message'), code))
            data = payload.get('data') or {}
            result = data.get('result') or {}
            text = self._text_from_ws(result.get('ws') or [])
            return self._update_segments(result, text, data.get('status') == 2)

        header = payload.get('header') or {}
        code = header.get('code')
        if code != 0:
            raise RuntimeError(_friendly_upstream_error(header.get('message'), code))
        text = ''
        result = {}
        result_payload = (payload.get('payload') or {}).get('result')
        if result_payload and result_payload.get('text'):
            decoded = base64.b64decode(result_payload['text']).decode('utf-8')
            try:
                result = json.loads(decoded)
                if isinstance(result, dict):
                    text = self._text_from_ws(result.get('ws') or [])
                    if not text:
                        text = _clean(result.get('text'))
                else:
                    text = _clean(result)
                    result = {'text': text}
            except json.JSONDecodeError:
                text = decoded
                result = {'text': text}
        return self._update_segments(result, text, header.get('status') == 2)

    def _text_from_ws(self, words):
        result = ''
        for item in words:
            for candidate in item.get('cw', []):
                result += candidate.get('w', '')
        return result

    def _segment_sort_key(self, key):
        try:
            return (0, int(key))
        except (TypeError, ValueError):
            return (1, str(key))

    def _current_text(self):
        return ''.join(
            self.segment_map[key]
            for key in sorted(self.segment_map, key=self._segment_sort_key)
        )

    def _apply_replacements(self, text):
        if not text or not self.params.get('global_replace') or not self.params.get('replace_words'):
            return text
        result = text
        for line in self.params['replace_words'].splitlines():
            line = line.strip()
            if not line or ':' not in line:
                continue
            old_word, new_word = line.split(':', 1)
            old_word = old_word.strip()
            new_word = new_word.strip()
            if old_word and new_word:
                result = result.replace(old_word, new_word)
        return result

    def _update_segments(self, result, text, session_final=False):
        sn = result.get('sn')
        pgs = result.get('pgs')
        rg = result.get('rg') or []
        is_sentence_final = _truthy_protocol_value(result.get('ls'))

        if sn is None and text:
            self.fallback_sn += 1
            sn = self.fallback_sn

        if pgs == 'rpl':
            if len(rg) == 2:
                try:
                    start, end = int(rg[0]), int(rg[1])
                except (TypeError, ValueError):
                    start, end = 0, -1
                for index in range(start, end + 1):
                    self.segment_map.pop(index, None)

        if sn is not None:
            try:
                sn_key = int(sn)
            except (TypeError, ValueError):
                sn_key = sn
            self.segment_map[sn_key] = text

        current_text = self._current_text()
        finalized_text = ''
        if (is_sentence_final or session_final) and current_text:
            is_sentence_final = True
            finalized_text = current_text
            self.final_sentences.append(finalized_text)
            self.segment_map.clear()
            current_text = ''

        final_sentences = [self._apply_replacements(item) for item in self.final_sentences]
        display_current_text = self._apply_replacements(current_text)
        display_text = self._apply_replacements(text)
        display_sentence_text = self._apply_replacements(finalized_text or current_text)
        final_text = ''.join(final_sentences)
        self.last_full_text = final_text + current_text
        return {
            'text': display_text,
            'full_text': final_text + display_current_text,
            'final_text': final_text,
            'current_text': display_current_text,
            'sentence_text': display_sentence_text,
            'final_sentences': final_sentences,
            'is_sentence_final': is_sentence_final,
            'is_final': bool(session_final),
            'sn': sn,
            'pgs': pgs or '',
            'rg': rg,
            'ls': is_sentence_final,
        }


def _stream_file_transcription(params, pcm_path, raw_debug=False):
    session = OnlineIatSession(params)

    def encode_event(event):
        return json.dumps(event, ensure_ascii=False) + '\n'

    def sender():
        try:
            frame_size = 1280
            with open(pcm_path, 'rb') as fp:
                while not session.closed.is_set():
                    chunk = fp.read(frame_size)
                    if not chunk:
                        session.send_audio(b'', is_last=True)
                        break
                    session.send_audio(chunk)
                    time.sleep(0.04)
        except Exception as exc:
            session._publish('error', {'error': str(exc), 'iat_type': params['iat_type']})

    try:
        session.start()
        if not session.wait_connected():
            yield '错误: 连接听写服务超时\n'
            session.close(send_last=False)
            return

        threading.Thread(target=sender, daemon=True).start()
        while True:
            event = session.queue.get()
            event_type = event.get('type')
            if raw_debug:
                yield encode_event(event)
            elif event_type == 'result':
                yield event.get('text', '')
            elif event_type == 'error':
                if not raw_debug:
                    yield '\n错误: ' + event.get('error', '未知错误') + '\n'
                break
            elif event_type in ('stopped', 'disconnected'):
                break
    finally:
        session.close(send_last=False)


def _save_and_convert_upload(audio_file):
    suffix = os.path.splitext(audio_file.filename or '')[1] or '.wav'
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        audio_file.save(tmp.name)
        input_path = tmp.name

    converted_path = input_path
    try:
        converted_path, convert_error = AudioConverter.convert_to_pcm_raw(input_path)
        if convert_error:
            raise RuntimeError(convert_error)
        return input_path, converted_path
    except Exception:
        if os.path.exists(input_path):
            os.unlink(input_path)
        raise


@iat_bp.route('/api/iat/file', methods=['POST'])
def iat_file_transcribe():
    if 'audio' not in request.files:
        return jsonify({'error': '没有上传音频文件'}), 400
    audio_file = request.files['audio']
    if not audio_file.filename:
        return jsonify({'error': '没有选择文件'}), 400

    params = _build_params(request.form)
    raw_debug = _clean(request.form.get('raw_debug')) == '1'
    missing = _missing_credentials(params)
    if missing:
        return jsonify({'error': '缺少鉴权参数：' + '、'.join(missing)}), 400

    try:
        input_path, converted_path = _save_and_convert_upload(audio_file)
    except Exception as exc:
        return jsonify({'error': str(exc)}), 500

    def generate():
        try:
            yield from _stream_file_transcription(params, converted_path, raw_debug=raw_debug)
        finally:
            for path in {input_path, converted_path}:
                try:
                    if path and os.path.exists(path):
                        os.unlink(path)
                except Exception:
                    pass

    mimetype = 'application/x-ndjson; charset=utf-8' if raw_debug else 'text/plain; charset=utf-8'
    return Response(generate(), mimetype=mimetype)


@iat_bp.route('/api/iat_transcribe', methods=['POST'])
def iat_transcribe():
    """Backward-compatible file transcription endpoint."""
    return iat_file_transcribe()


active_iat_sessions = {}
active_iat_lock = threading.Lock()


def init_socketio_events(socketio):
    @socketio.on('iat_start')
    def handle_iat_start(data):
        params = _build_params(data or {})
        sid = request.sid
        event_identity = {
            'iat_type': params['iat_type'],
            'client_session_id': params.get('client_session_id', ''),
        }
        _iat_log(
            "[IAT] socket start sid=%s type=%s endpoint=%s language=%s accent=%s has_appid=%s has_key=%s has_secret=%s",
            sid,
            params['iat_type'],
            params['endpoint'],
            params['language'],
            params['accent'],
            bool(params.get('appid')),
            bool(params.get('api_key')),
            bool(params.get('api_secret')),
        )
        missing = _missing_credentials(params)
        if missing:
            _iat_log("[IAT] socket start rejected sid=%s missing=%s", sid, missing)
            emit('iat_error', {'error': '缺少鉴权参数：' + '、'.join(missing), 'retryable': False, **event_identity})
            return

        with active_iat_lock:
            old_session = active_iat_sessions.pop(sid, None)
        if old_session:
            old_session.close()

        try:
            session = OnlineIatSession(params, socketio=socketio, room=sid)
            with active_iat_lock:
                active_iat_sessions[sid] = session
            session.start()
            if not session.wait_connected():
                with active_iat_lock:
                    active_iat_sessions.pop(sid, None)
                session.close(send_last=False)
                _iat_log("[IAT] upstream connect timeout sid=%s type=%s", sid, params['iat_type'])
                emit('iat_error', {'error': '连接听写服务超时', 'retryable': True, **event_identity})
                return
        except Exception as exc:
            with active_iat_lock:
                active_iat_sessions.pop(sid, None)
            _iat_log("[IAT] socket start failed sid=%s type=%s", sid, params['iat_type']); _iat_log(traceback.format_exc())
            emit('iat_error', {
                'error': str(exc),
                'retryable': _is_retryable_upstream_error(exc),
                **event_identity,
            })

    @socketio.on('iat_audio')
    def handle_iat_audio(data):
        sid = request.sid
        with active_iat_lock:
            session = active_iat_sessions.get(sid)
        if not session:
            return
        if session.closed.is_set():
            with active_iat_lock:
                if active_iat_sessions.get(sid) is session:
                    active_iat_sessions.pop(sid, None)
            return

        try:
            audio = base64.b64decode((data or {}).get('audio', ''))
            sample_rate = int((data or {}).get('sample_rate') or 16000)
            sent = session.send_audio(audio, sample_rate=sample_rate)
            if not sent:
                _iat_log(
                    "[IAT] audio dropped not connected sid=%s type=%s bytes=%s",
                    sid,
                    session.params['iat_type'],
                    len(audio),
                )
        except Exception as exc:
            _iat_log("[IAT] audio failed sid=%s type=%s", sid, session.params['iat_type']); _iat_log(traceback.format_exc())
            emit('iat_error', {
                'error': str(exc),
                'iat_type': session.params['iat_type'],
                'client_session_id': session.params.get('client_session_id', ''),
                'retryable': _is_retryable_upstream_error(exc),
            })

    @socketio.on('iat_stop')
    def handle_iat_stop():
        sid = request.sid
        with active_iat_lock:
            session = active_iat_sessions.pop(sid, None)
        if session:
            sent = session.finish_audio()
            _iat_log(
                "[IAT] socket stop sid=%s type=%s last_sent=%s audio_frames=%s audio_bytes=%s results=%s",
                sid,
                session.params['iat_type'],
                sent,
                session.audio_frame_count,
                session.audio_bytes_total,
                session.result_count,
            )
            if not sent:
                session.close(send_last=False)
                emit('iat_stopped', {
                    'iat_type': session.params['iat_type'],
                    'client_session_id': session.params.get('client_session_id', ''),
                })
        else:
            _iat_log("[IAT] socket stop without session sid=%s", sid)
            emit('iat_stopped', {'iat_type': ''})

    @socketio.on('disconnect')
    def handle_disconnect():
        sid = request.sid
        with active_iat_lock:
            session = active_iat_sessions.pop(sid, None)
        if session:
            session.close()
            _iat_log(
                "[IAT] socket disconnect sid=%s type=%s audio_frames=%s audio_bytes=%s results=%s",
                sid,
                session.params['iat_type'],
                session.audio_frame_count,
                session.audio_bytes_total,
                session.result_count,
            )
