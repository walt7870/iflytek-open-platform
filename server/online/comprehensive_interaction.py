#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""综合体验：在线 IAT -> MaaS LLM -> TTS 的会话编排。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import os
import queue
import re
import ssl
import threading
import time
import uuid
import wave
from dataclasses import dataclass, field
from email.utils import formatdate
from typing import Any, Callable, Iterable
from urllib.parse import urlencode, urlparse

import websocket
from flask import Blueprint, jsonify, request

from config import get_api_credentials, get_service_url
from online.iat_transcription import OnlineIatSession, _build_params as build_iat_params
from online.speech_synthesis import TTS_SPEAKERS
from online.super_smart_tts import SUPER_SMART_TTS_SPEAKERS


comprehensive_bp = Blueprint("comprehensive_interaction", __name__)
NAMESPACE = "/comprehensive"
DEFAULT_LLM_ENDPOINT = "wss://maas-api.cn-huabei-1.xf-yun.com/v1.1/chat"
DEFAULT_SUPER_TTS_ENDPOINT = "wss://cbm01.cn-huabei-1.xf-yun.com/v1/private/mcd9m97e6"
DEFAULT_MODEL = "xopdeepseekv4flash"
DEFAULT_SUPER_VOICE = "x6_lingxiaoxuan_pro"
MAX_AUDIO_CHUNK_BYTES = 128 * 1024
MAX_UTTERANCE_BYTES = 400 * 1024
MAX_TEXT_CHARS = 2000
MAX_PROMPT_CHARS = 4000
MAX_HISTORY_MESSAGES = 12
MAX_HISTORY_CHARS = 12000
TTS_CHUNK_BYTES = 8192

DEFAULT_ROLE_PROMPT = (
    "你是一名自然、可靠的中文语音助手。回答要口语化、简洁，适合直接播报；"
    "不确定时明确说明，不编造事实。"
)

KNOWN_SUPER_VOICE_CODES = {
    "x6_lingfeibo_pro",
    "x6_lingfeiyi_pro",
    "x4_lingxiaoxuan_oral",
    "x4_lingfeizhe_oral",
    "x4_lingfeiyi_oral",
    "x4_lingyuzhao_oral",
    "x4_lingxiaoyue_oral",
    "x4_lingxiaoqi_oral",
    "x4_lingyuyan_oral",
}

SUPER_VOICE_OPTIONS = {
    **{
        code: info
        for code, info in SUPER_SMART_TTS_SPEAKERS.items()
        if code in KNOWN_SUPER_VOICE_CODES
    },
    DEFAULT_SUPER_VOICE: {
        "name": "聆小璇-超拟人对话",
        "code": DEFAULT_SUPER_VOICE,
        "language": "zh-cn",
        "gender": "女声",
        "style": "自然对话",
    },
}

STANDARD_VOICE_OPTIONS = {
    "xiaoyan": {
        "name": "讯飞小燕",
        "code": "xiaoyan",
        "language": "zh-cn",
        "language_name": "普通话",
        "gender": "女声",
    },
    **TTS_SPEAKERS,
}


def _models() -> list[str]:
    configured = os.getenv("COMPREHENSIVE_LLM_MODELS", "")
    values = [item.strip() for item in configured.split(",") if item.strip()]
    return values or [DEFAULT_MODEL]


def _clamp(value: Any, fallback: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = fallback
    return max(minimum, min(maximum, parsed))


def _clean_text(value: Any, maximum: int, fallback: str = "") -> str:
    text = str(value or "").strip()
    return (text or fallback)[:maximum]


def _truthy(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def default_config() -> dict[str, Any]:
    return {
        "iat_type": "zh_en_llm",
        "model": _models()[0],
        "temperature": 0.4,
        "max_tokens": 1024,
        "tts_provider": "super_smart",
        "voice": DEFAULT_SUPER_VOICE,
        "role_prompt": DEFAULT_ROLE_PROMPT,
        "tts_no_interrupt": True,
        "interrupt_word": "停一下",
        "silence_ms": 320,
        "min_speech_ms": 350,
        "threshold": 0.018,
        "pre_speech_ms": 250,
        "max_speech_ms": 10000,
    }


def normalize_config(source: Any) -> dict[str, Any]:
    source = source if isinstance(source, dict) else {}
    defaults = default_config()
    iat_type = source.get("iat_type")
    if iat_type not in {"standard", "zh_en_llm"}:
        iat_type = defaults["iat_type"]
    provider = source.get("tts_provider")
    if provider not in {"standard", "super_smart"}:
        provider = defaults["tts_provider"]
    model = str(source.get("model") or defaults["model"])
    if model not in _models():
        model = defaults["model"]
    voices = STANDARD_VOICE_OPTIONS if provider == "standard" else SUPER_VOICE_OPTIONS
    voice = str(source.get("voice") or defaults["voice"])
    if provider == "standard" and voice in STANDARD_VOICE_OPTIONS:
        voice = STANDARD_VOICE_OPTIONS[voice]["code"]
    valid_voice_codes = {item.get("code", key) for key, item in voices.items()}
    if voice not in valid_voice_codes:
        voice = "xiaoyan" if provider == "standard" else defaults["voice"]

    return {
        "iat_type": iat_type,
        "model": model,
        "temperature": _clamp(source.get("temperature"), 0.4, 0.0, 1.0),
        "max_tokens": int(_clamp(source.get("max_tokens"), 1024, 128, 2048)),
        "tts_provider": provider,
        "voice": voice,
        "role_prompt": _clean_text(source.get("role_prompt"), MAX_PROMPT_CHARS, DEFAULT_ROLE_PROMPT),
        "tts_no_interrupt": _truthy(source.get("tts_no_interrupt"), True),
        "interrupt_word": _clean_text(source.get("interrupt_word"), 12, "停一下"),
        "silence_ms": int(_clamp(source.get("silence_ms"), 320, 250, 800)),
        "min_speech_ms": int(_clamp(source.get("min_speech_ms"), 350, 300, 800)),
        "threshold": _clamp(source.get("threshold"), 0.018, 0.006, 0.05),
        "pre_speech_ms": int(_clamp(source.get("pre_speech_ms"), 250, 100, 500)),
        "max_speech_ms": int(_clamp(source.get("max_speech_ms"), 10000, 3000, 15000)),
    }


def public_config() -> dict[str, Any]:
    spark = get_api_credentials("spark") or {}
    tts = get_api_credentials("tts") or {}
    iat = build_iat_params({"iat_type": "zh_en_llm"})
    standard_voices = sorted(
        (
            {
                "id": key,
                "code": value["code"],
                "name": value["name"],
                "language": value.get("language_name") or value.get("language", ""),
                "gender": value.get("gender", ""),
            }
            for key, value in STANDARD_VOICE_OPTIONS.items()
        ),
        key=lambda item: (0 if item["code"] == "xiaoyan" else 1, item["language"], item["name"]),
    )
    super_voices = [
        {
            "id": code,
            "code": info.get("code", code),
            "name": info.get("name", code),
            "language": info.get("language", "zh-cn"),
            "gender": info.get("gender", ""),
        }
        for code, info in SUPER_VOICE_OPTIONS.items()
    ]
    return {
        "ready": {
            "iat": all(iat.get(key) for key in ("appid", "api_key", "api_secret")),
            "llm": all(spark.get(key) for key in ("app_id", "api_key", "api_secret")),
            "tts": bool(
                (tts.get("appid") and tts.get("key") and tts.get("secret"))
                or (spark.get("app_id") and spark.get("api_key") and spark.get("api_secret"))
            ),
        },
        "defaults": default_config(),
        "options": {
            "iat_types": [
                {"value": "zh_en_llm", "label": "中英大模型听写"},
                {"value": "standard", "label": "语音听写标准版"},
            ],
            "models": _models(),
            "tts_providers": [
                {"value": "super_smart", "label": "超拟人合成"},
                {"value": "standard", "label": "在线语音合成"},
            ],
            "voices": {"super_smart": super_voices, "standard": standard_voices},
        },
        "limits": {
            "audio_chunk_bytes": MAX_AUDIO_CHUNK_BYTES,
            "utterance_bytes": MAX_UTTERANCE_BYTES,
            "text_chars": MAX_TEXT_CHARS,
            "prompt_chars": MAX_PROMPT_CHARS,
            "history_messages": MAX_HISTORY_MESSAGES,
        },
    }


@comprehensive_bp.route("/api/comprehensive/config", methods=["GET"])
def get_comprehensive_config():
    return jsonify(public_config())


def take_ready_sentences(buffer: str, force: bool = False) -> tuple[list[str], str]:
    ready: list[str] = []
    current = ""
    for char in buffer:
        current += char
        length = len(current.strip())
        strong = char in "。！？!?\n"
        soft = char in "，,；;：:" and length >= 10
        length_boundary = length >= 26
        if strong or soft or length_boundary:
            sentence = current.strip()
            if sentence:
                ready.append(sentence)
            current = ""
    if force and current.strip():
        ready.append(current.strip())
        current = ""
    return ready, current


def _normalize_interrupt_text(value: str) -> str:
    return re.sub(r"[\s，。！？、,.!?;；:：'\"]+", "", (value or "").lower())


def matches_interrupt(text: str, word: str) -> bool:
    normalized_text = _normalize_interrupt_text(text)
    normalized_word = _normalize_interrupt_text(word)
    return bool(normalized_word and normalized_word in normalized_text)


def _friendly_upstream_error(message: Any, fallback: str) -> str:
    detail = str(message or fallback)
    if "parameter.tts.vcn" in detail and "must be one of" in detail:
        return "当前发音人未获得超拟人合成权限，请切换发音人"
    return detail if len(detail) <= 300 else detail[:300] + "…"


def _signed_ws_url(endpoint: str, api_key: str, api_secret: str) -> str:
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"ws", "wss"} or not parsed.netloc:
        raise ValueError("上游 WebSocket 地址无效")
    date = formatdate(timeval=None, localtime=False, usegmt=True)
    path = parsed.path or "/"
    default_port = (parsed.scheme == "ws" and parsed.port == 80) or (
        parsed.scheme == "wss" and parsed.port == 443
    )
    host = parsed.hostname or parsed.netloc
    if parsed.port and not default_port:
        host = f"{host}:{parsed.port}"
    origin = f"host: {host}\ndate: {date}\nGET {path} HTTP/1.1"
    signature = base64.b64encode(
        hmac.new(api_secret.encode(), origin.encode(), hashlib.sha256).digest()
    ).decode()
    authorization = base64.b64encode(
        (
            f'api_key="{api_key}", algorithm="hmac-sha256", '
            f'headers="host date request-line", signature="{signature}"'
        ).encode()
    ).decode()
    separator = "&" if parsed.query else "?"
    return endpoint + separator + urlencode(
        {"authorization": authorization, "date": date, "host": host}
    )


class MaaSChatClient:
    def __init__(self, config: dict[str, Any]):
        spark = get_api_credentials("spark") or {}
        self.app_id = spark.get("app_id", "")
        self.api_key = spark.get("api_key", "")
        self.api_secret = spark.get("api_secret", "")
        self.endpoint = os.getenv("COMPREHENSIVE_LLM_ENDPOINT", DEFAULT_LLM_ENDPOINT)
        self.config = config

    def stream(self, messages: list[dict[str, str]]) -> Iterable[str]:
        if not all((self.app_id, self.api_key, self.api_secret)):
            raise RuntimeError("服务端未配置 SPARK_APP_ID / SPARK_API_KEY / SPARK_API_SECRET")
        ws = websocket.create_connection(
            _signed_ws_url(self.endpoint, self.api_key, self.api_secret),
            timeout=20,
            sslopt={"cert_reqs": ssl.CERT_REQUIRED},
        )
        try:
            ws.send(
                json.dumps(
                    {
                        "header": {"app_id": self.app_id, "uid": "kfpt-comprehensive"},
                        "parameter": {
                            "chat": {
                                "domain": self.config["model"],
                                "temperature": self.config["temperature"],
                                "max_tokens": self.config["max_tokens"],
                            }
                        },
                        "payload": {"message": {"text": messages}},
                    },
                    ensure_ascii=False,
                )
            )
            while True:
                raw = ws.recv()
                if not raw:
                    break
                message = json.loads(raw)
                header = message.get("header") or {}
                code = int(header.get("code") or 0)
                if code:
                    raise RuntimeError(_friendly_upstream_error(header.get("message"), f"大模型调用失败：{code}"))
                choices = (message.get("payload") or {}).get("choices") or {}
                items = choices.get("text") or []
                if items:
                    content = str(items[0].get("content") or "")
                    if content:
                        yield content
                if int(choices.get("status") or header.get("status") or 0) == 2:
                    break
        finally:
            ws.close()


def _tts_credentials() -> dict[str, str]:
    tts = get_api_credentials("tts") or {}
    spark = get_api_credentials("spark") or {}
    return {
        "appid": tts.get("appid") or spark.get("app_id") or "",
        "api_key": tts.get("key") or spark.get("api_key") or "",
        "api_secret": tts.get("secret") or spark.get("api_secret") or "",
    }


class TtsClient:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.credentials = _tts_credentials()

    def synthesize(self, text: str) -> tuple[bytes, str]:
        if not all(self.credentials.values()):
            raise RuntimeError("服务端未配置 TTS 凭证")
        if self.config["tts_provider"] == "standard":
            return self._standard(text)
        return self._super_smart(text)

    def _standard(self, text: str) -> tuple[bytes, str]:
        endpoint = get_service_url("tts") or "wss://tts-api.xfyun.cn/v2/tts"
        ws = websocket.create_connection(
            _signed_ws_url(endpoint, self.credentials["api_key"], self.credentials["api_secret"]),
            timeout=30,
            sslopt={"cert_reqs": ssl.CERT_REQUIRED},
        )
        audio = bytearray()
        try:
            ws.send(
                json.dumps(
                    {
                        "common": {"app_id": self.credentials["appid"]},
                        "business": {
                            "aue": "raw",
                            "auf": "audio/L16;rate=16000",
                            "vcn": self.config["voice"],
                            "tte": "utf8",
                        },
                        "data": {
                            "status": 2,
                            "text": base64.b64encode(text.encode()).decode(),
                        },
                    },
                    ensure_ascii=False,
                )
            )
            while True:
                message = json.loads(ws.recv())
                code = int(message.get("code") or 0)
                if code:
                    raise RuntimeError(_friendly_upstream_error(message.get("message"), f"在线语音合成失败：{code}"))
                data = message.get("data") or {}
                if data.get("audio"):
                    audio.extend(base64.b64decode(data["audio"]))
                if int(data.get("status") or 0) == 2:
                    break
        finally:
            ws.close()
        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(bytes(audio))
        return output.getvalue(), "audio/wav"

    def _super_smart(self, text: str) -> tuple[bytes, str]:
        endpoint = os.getenv("COMPREHENSIVE_SUPER_TTS_ENDPOINT", DEFAULT_SUPER_TTS_ENDPOINT)
        ws = websocket.create_connection(
            _signed_ws_url(endpoint, self.credentials["api_key"], self.credentials["api_secret"]),
            timeout=30,
            sslopt={"cert_reqs": ssl.CERT_REQUIRED},
        )
        audio = bytearray()
        try:
            ws.send(
                json.dumps(
                    {
                        "header": {"app_id": self.credentials["appid"], "status": 2},
                        "parameter": {
                            "tts": {
                                "vcn": self.config["voice"],
                                "volume": 50,
                                "speed": 50,
                                "pitch": 50,
                                "rhy": 0,
                                "bgs": 0,
                                "reg": 0,
                                "rdn": 0,
                                "audio": {
                                    "encoding": "lame",
                                    "sample_rate": 24000,
                                    "channels": 1,
                                    "bit_depth": 16,
                                    "frame_size": 0,
                                },
                            }
                        },
                        "payload": {
                            "text": {
                                "encoding": "utf8",
                                "compress": "raw",
                                "format": "plain",
                                "status": 2,
                                "seq": 0,
                                "text": base64.b64encode(text.encode()).decode(),
                            }
                        },
                    },
                    ensure_ascii=False,
                )
            )
            while True:
                message = json.loads(ws.recv())
                header = message.get("header") or {}
                code = int(header.get("code") or 0)
                if code:
                    raise RuntimeError(_friendly_upstream_error(header.get("message"), f"超拟人合成失败：{code}"))
                payload = message.get("payload") or {}
                item = payload.get("audio") or {}
                if item.get("audio"):
                    audio.extend(base64.b64decode(item["audio"]))
                if int(item.get("status") or header.get("status") or 0) == 2:
                    break
        finally:
            ws.close()
        if not audio:
            raise RuntimeError("超拟人合成未返回音频")
        return bytes(audio), "audio/mpeg"


@dataclass
class TurnState:
    turn_id: str
    trace_id: str
    started_at: float = field(default_factory=time.monotonic)
    cancel: threading.Event = field(default_factory=threading.Event)
    iat: Any = None
    audio_bytes: int = 0
    final_text: str = ""


@dataclass
class ConversationState:
    sid: str
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    config: dict[str, Any] = field(default_factory=default_config)
    history: list[dict[str, str]] = field(default_factory=list)
    current_turn: TurnState | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)


class ComprehensiveService:
    def __init__(
        self,
        socketio: Any,
        llm_factory: Callable[[dict[str, Any]], Any] = MaaSChatClient,
        tts_factory: Callable[[dict[str, Any]], Any] = TtsClient,
        iat_factory: Callable[..., Any] = OnlineIatSession,
    ):
        self.socketio = socketio
        self.llm_factory = llm_factory
        self.tts_factory = tts_factory
        self.iat_factory = iat_factory
        self.sessions: dict[str, ConversationState] = {}
        self.lock = threading.RLock()

    def emit(self, state: ConversationState, event_type: str, payload: dict[str, Any] | None = None, turn: TurnState | None = None):
        body = {
            "session_id": state.session_id,
            "turn_id": turn.turn_id if turn else "",
            "event_type": event_type,
            "timestamp": int(time.time() * 1000),
            "payload": payload or {},
        }
        self.socketio.emit("comprehensive_event", body, room=state.sid, namespace=NAMESPACE)

    def _diagnostic(self, state: ConversationState, turn: TurnState, stage: str, detail: dict[str, Any] | None = None):
        self.emit(
            state,
            "diagnostic",
            {
                "stage": stage,
                "elapsed_ms": round((time.monotonic() - turn.started_at) * 1000),
                "detail": detail or {},
            },
            turn,
        )

    def get_state(self, sid: str, config: Any = None) -> ConversationState:
        with self.lock:
            state = self.sessions.get(sid)
            if not state:
                state = ConversationState(sid=sid)
                self.sessions[sid] = state
        if config is not None:
            state.config = normalize_config(config)
        return state

    def start_session(self, sid: str, payload: Any):
        state = self.get_state(sid, (payload or {}).get("config"))
        self.emit(state, "session_ready", {"config": state.config, "ready": public_config()["ready"]})

    def _new_turn(self, state: ConversationState, payload: dict[str, Any]) -> TurnState:
        with state.lock:
            if state.current_turn:
                state.current_turn.cancel.set()
                if state.current_turn.iat:
                    state.current_turn.iat.close(send_last=False)
            turn = TurnState(
                turn_id=str(payload.get("turn_id") or uuid.uuid4()),
                trace_id=str(payload.get("trace_id") or uuid.uuid4()),
            )
            state.current_turn = turn
            return turn

    def start_audio(self, sid: str, payload: Any):
        payload = payload if isinstance(payload, dict) else {}
        state = self.get_state(sid, payload.get("config"))
        turn = self._new_turn(state, payload)
        params = build_iat_params({"iat_type": state.config["iat_type"], "client_session_id": turn.turn_id})
        try:
            turn.iat = self.iat_factory(params, socketio=None)
            turn.iat.start()
            self.socketio.start_background_task(self._consume_iat, state, turn)
            self.emit(state, "audio_started", {"trace_id": turn.trace_id}, turn)
        except Exception as exc:
            self._fail(state, turn, "iat", exc)

    def audio_chunk(self, sid: str, payload: Any):
        payload = payload if isinstance(payload, dict) else {}
        state = self.get_state(sid)
        turn = state.current_turn
        if not turn or str(payload.get("turn_id") or "") != turn.turn_id or turn.cancel.is_set():
            return
        try:
            audio = base64.b64decode(payload.get("audio") or "", validate=True)
            if not audio or len(audio) > MAX_AUDIO_CHUNK_BYTES:
                raise ValueError("音频分片为空或超过限制")
            turn.audio_bytes += len(audio)
            if turn.audio_bytes > MAX_UTTERANCE_BYTES:
                raise ValueError("单句音频超过大小限制")
            if not turn.iat.send_audio(audio, sample_rate=16000):
                raise RuntimeError("听写连接尚未就绪")
            if turn.audio_bytes == len(audio):
                self._diagnostic(state, turn, "audio_received", {"bytes": len(audio)})
        except Exception as exc:
            self._fail(state, turn, "audio", exc)

    def end_audio(self, sid: str, payload: Any):
        payload = payload if isinstance(payload, dict) else {}
        state = self.get_state(sid)
        turn = state.current_turn
        if not turn or str(payload.get("turn_id") or "") != turn.turn_id:
            return
        if not turn.iat.finish_audio():
            self._fail(state, turn, "iat", RuntimeError("听写连接未能正常收尾"))

    def _consume_iat(self, state: ConversationState, turn: TurnState):
        deadline = time.monotonic() + 90
        while not turn.cancel.is_set() and time.monotonic() < deadline:
            try:
                event = turn.iat.queue.get(timeout=1)
            except queue.Empty:
                continue
            event_type = event.get("type")
            if event_type == "result":
                text = str(event.get("full_text") or event.get("sentence_text") or event.get("text") or "")
                if text:
                    self.emit(state, "asr_partial", {"text": text}, turn)
                if event.get("is_final"):
                    final_text = str(event.get("final_text") or text).strip()
                    if not final_text:
                        self._fail(state, turn, "iat", RuntimeError("没有识别到有效语音"))
                        return
                    turn.final_text = final_text
                    self.emit(state, "asr_final", {"text": final_text}, turn)
                    self._diagnostic(state, turn, "asr_done", {"chars": len(final_text)})
                    self._run_response(state, turn, final_text)
                    return
            elif event_type == "error":
                self._fail(state, turn, "iat", RuntimeError(event.get("error") or "听写失败"))
                return
        if not turn.cancel.is_set():
            self._fail(state, turn, "iat", TimeoutError("听写结果等待超时"))

    def text_turn(self, sid: str, payload: Any):
        payload = payload if isinstance(payload, dict) else {}
        state = self.get_state(sid, payload.get("config"))
        text = _clean_text(payload.get("text"), MAX_TEXT_CHARS)
        if not text:
            self.emit(state, "error", {"stage": "input", "message": "请输入对话内容"})
            return
        turn = self._new_turn(state, payload)
        self.emit(state, "user_text", {"text": text}, turn)
        self.socketio.start_background_task(self._run_response, state, turn, text)

    def _trim_history(self, history: list[dict[str, str]]) -> list[dict[str, str]]:
        trimmed = history[-MAX_HISTORY_MESSAGES:]
        while sum(len(item.get("content", "")) for item in trimmed) > MAX_HISTORY_CHARS and len(trimmed) > 2:
            trimmed.pop(0)
        return trimmed

    def _run_response(self, state: ConversationState, turn: TurnState, user_text: str):
        if turn.cancel.is_set():
            return
        state.history.append({"role": "user", "content": user_text})
        state.history = self._trim_history(state.history)
        messages = [{"role": "system", "content": state.config["role_prompt"]}, *state.history]
        sentence_queue: queue.Queue[Any] = queue.Queue()
        tts_errors: list[str] = []

        def tts_worker():
            first_audio = True
            client = self.tts_factory(state.config)
            while True:
                item = sentence_queue.get()
                if item is None:
                    break
                sentence_seq, sentence = item
                if turn.cancel.is_set():
                    continue
                try:
                    self.emit(state, "tts_start", {"sentence_seq": sentence_seq, "text": sentence}, turn)
                    audio, mime = client.synthesize(sentence)
                    for index, offset in enumerate(range(0, len(audio), TTS_CHUNK_BYTES)):
                        if turn.cancel.is_set():
                            break
                        chunk = audio[offset:offset + TTS_CHUNK_BYTES]
                        self.emit(
                            state,
                            "tts_audio_chunk",
                            {
                                "sentence_seq": sentence_seq,
                                "chunk_index": index,
                                "audio": base64.b64encode(chunk).decode(),
                                "mime": mime,
                                "is_last": offset + TTS_CHUNK_BYTES >= len(audio),
                            },
                            turn,
                        )
                        if first_audio:
                            first_audio = False
                            self._diagnostic(state, turn, "tts_first_chunk", {"bytes": len(chunk)})
                    if not turn.cancel.is_set():
                        self.emit(state, "tts_sentence_done", {"sentence_seq": sentence_seq}, turn)
                except Exception as exc:  # TTS failure should not discard the text response.
                    tts_errors.append(str(exc))
                    self.emit(state, "error", {"stage": "tts", "message": str(exc)}, turn)

        worker = threading.Thread(target=tts_worker, daemon=True)
        worker.start()
        assistant = ""
        buffer = ""
        sentence_seq = 0
        first_delta = True
        try:
            for delta in self.llm_factory(state.config).stream(messages):
                if turn.cancel.is_set():
                    break
                assistant += delta
                buffer += delta
                self.emit(state, "llm_delta", {"content": delta}, turn)
                if first_delta:
                    first_delta = False
                    self._diagnostic(state, turn, "llm_first_token")
                ready, buffer = take_ready_sentences(buffer)
                for sentence in ready:
                    sentence_seq += 1
                    self.emit(state, "reply_sentence", {"sentence_seq": sentence_seq, "text": sentence}, turn)
                    self._diagnostic(state, turn, "reply_sentence", {"chars": len(sentence)})
                    sentence_queue.put((sentence_seq, sentence))
            ready, _ = take_ready_sentences(buffer, force=True)
            for sentence in ready:
                sentence_seq += 1
                self.emit(state, "reply_sentence", {"sentence_seq": sentence_seq, "text": sentence}, turn)
                sentence_queue.put((sentence_seq, sentence))
        except Exception as exc:
            self._fail(state, turn, "llm", exc, clear_turn=False)
        finally:
            sentence_queue.put(None)
            worker.join(timeout=90)

        if turn.cancel.is_set():
            self.emit(state, "turn_cancelled", {}, turn)
        else:
            if assistant.strip():
                state.history.append({"role": "assistant", "content": assistant.strip()})
                state.history = self._trim_history(state.history)
            self._diagnostic(state, turn, "tts_done", {"sentences": sentence_seq})
            self.emit(
                state,
                "turn_done",
                {
                    "text": assistant.strip(),
                    "total_ms": round((time.monotonic() - turn.started_at) * 1000),
                    "tts_degraded": bool(tts_errors),
                },
                turn,
            )
        with state.lock:
            if state.current_turn is turn:
                state.current_turn = None

    def interrupt_audio(self, sid: str, payload: Any):
        payload = payload if isinstance(payload, dict) else {}
        state = self.get_state(sid)
        audio_raw = payload.get("audio") or ""
        try:
            audio = base64.b64decode(audio_raw, validate=True)
            if not audio or len(audio) > MAX_AUDIO_CHUNK_BYTES:
                raise ValueError("打断音频为空或超过限制")
        except Exception as exc:
            self.emit(state, "error", {"stage": "interrupt", "message": str(exc)})
            return
        self.socketio.start_background_task(self._recognize_interrupt, state, audio)

    def _recognize_interrupt(self, state: ConversationState, audio: bytes):
        params = build_iat_params({"iat_type": state.config["iat_type"]})
        session = self.iat_factory(params, socketio=None)
        try:
            session.start()
            if not session.wait_connected(timeout=10):
                raise TimeoutError("打断词听写连接超时")
            session.send_audio(audio, sample_rate=16000)
            session.finish_audio()
            deadline = time.monotonic() + 20
            final_text = ""
            while time.monotonic() < deadline:
                try:
                    event = session.queue.get(timeout=1)
                except queue.Empty:
                    continue
                if event.get("type") == "error":
                    raise RuntimeError(event.get("error") or "打断词识别失败")
                if event.get("type") == "result" and event.get("is_final"):
                    final_text = str(event.get("final_text") or event.get("full_text") or "")
                    break
            turn = state.current_turn
            if matches_interrupt(final_text, state.config["interrupt_word"]):
                if turn:
                    turn.cancel.set()
                self.emit(state, "interrupt_detected", {"text": final_text}, turn)
            else:
                self.emit(state, "interrupt_ignored", {"text": final_text}, turn)
        except Exception as exc:
            self.emit(state, "error", {"stage": "interrupt", "message": str(exc)}, state.current_turn)
        finally:
            session.close(send_last=False)

    def cancel_turn(self, sid: str):
        state = self.get_state(sid)
        turn = state.current_turn
        if turn:
            turn.cancel.set()
            if turn.iat:
                turn.iat.close(send_last=False)
            self.emit(state, "turn_cancelled", {}, turn)

    def reset(self, sid: str, remove: bool = False):
        with self.lock:
            state = self.sessions.get(sid)
            if not state:
                return
            self.cancel_turn(sid)
            state.history.clear()
            state.session_id = str(uuid.uuid4())
            if remove:
                self.sessions.pop(sid, None)
            else:
                self.emit(state, "session_reset", {})

    def _fail(self, state: ConversationState, turn: TurnState, stage: str, exc: Exception, clear_turn: bool = True):
        turn.cancel.set()
        if turn.iat:
            turn.iat.close(send_last=False)
        self.emit(state, "error", {"stage": stage, "message": str(exc)}, turn)
        if clear_turn:
            with state.lock:
                if state.current_turn is turn:
                    state.current_turn = None


def init_socketio_events(socketio: Any) -> ComprehensiveService:
    service = ComprehensiveService(socketio)

    @socketio.on("connect", namespace=NAMESPACE)
    def on_connect():
        service.get_state(request.sid)

    @socketio.on("comprehensive_session_start", namespace=NAMESPACE)
    def on_session_start(payload):
        service.start_session(request.sid, payload or {})

    @socketio.on("comprehensive_audio_start", namespace=NAMESPACE)
    def on_audio_start(payload):
        service.start_audio(request.sid, payload or {})

    @socketio.on("comprehensive_audio_chunk", namespace=NAMESPACE)
    def on_audio_chunk(payload):
        service.audio_chunk(request.sid, payload or {})

    @socketio.on("comprehensive_audio_end", namespace=NAMESPACE)
    def on_audio_end(payload):
        service.end_audio(request.sid, payload or {})

    @socketio.on("comprehensive_text", namespace=NAMESPACE)
    def on_text(payload):
        service.text_turn(request.sid, payload or {})

    @socketio.on("comprehensive_interrupt_audio", namespace=NAMESPACE)
    def on_interrupt_audio(payload):
        service.interrupt_audio(request.sid, payload or {})

    @socketio.on("comprehensive_cancel_turn", namespace=NAMESPACE)
    def on_cancel_turn():
        service.cancel_turn(request.sid)

    @socketio.on("comprehensive_session_reset", namespace=NAMESPACE)
    def on_reset():
        service.reset(request.sid)

    @socketio.on("disconnect", namespace=NAMESPACE)
    def on_disconnect():
        service.reset(request.sid, remove=True)

    return service
