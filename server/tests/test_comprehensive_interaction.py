#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import queue
import sys
import unittest
from unittest.mock import patch

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

from online.comprehensive_interaction import (  # noqa: E402
    ComprehensiveService,
    TurnState,
    _friendly_upstream_error,
    _signed_ws_url,
    matches_interrupt,
    normalize_config,
    public_config,
    take_ready_sentences,
)


class FakeSocketIO:
    def __init__(self):
        self.events = []

    def emit(self, name, body, room=None, namespace=None):
        self.events.append((name, body, room, namespace))

    def start_background_task(self, target, *args, **kwargs):
        return target(*args, **kwargs)


class FakeLlm:
    def __init__(self, _config):
        pass

    def stream(self, _messages):
        yield "你好，"
        yield "这是综合体验测试。"


class FailingLlm:
    def __init__(self, _config):
        pass

    def stream(self, _messages):
        raise RuntimeError("mock llm failure")
        yield ""  # pragma: no cover


class FakeTts:
    def __init__(self, _config):
        pass

    def synthesize(self, text):
        return ((text.encode("utf-8") + b"-") * 1200, "audio/mpeg")


class FakeInterruptIat:
    def __init__(self, _params, socketio=None):
        self.queue = queue.Queue()

    def start(self):
        return None

    def wait_connected(self, timeout=10):
        return True

    def send_audio(self, _audio, sample_rate=16000):
        return True

    def finish_audio(self):
        self.queue.put({"type": "result", "is_final": True, "final_text": "请停一下。"})
        return True

    def close(self, send_last=False):
        return None


class ComprehensiveInteractionTests(unittest.TestCase):
    def test_normalize_config_clamps_and_filters_client_values(self):
        config = normalize_config(
            {
                "iat_type": "unknown",
                "model": "not-allowed",
                "temperature": 9,
                "max_tokens": 1,
                "role_prompt": "x" * 5000,
                "threshold": 0.5,
            }
        )
        self.assertEqual(config["iat_type"], "zh_en_llm")
        self.assertEqual(config["model"], "xopdeepseekv4flash")
        self.assertEqual(config["voice"], "x6_lingxiaoxuan_pro")
        self.assertEqual(config["temperature"], 1.0)
        self.assertEqual(config["max_tokens"], 128)
        self.assertEqual(len(config["role_prompt"]), 4000)
        self.assertEqual(config["threshold"], 0.05)

    def test_public_config_reports_readiness_without_secrets(self):
        def credentials(service):
            if service == "spark":
                return {"app_id": "app-secret", "api_key": "key-secret", "api_secret": "secret-secret"}
            return {"appid": "tts-app", "key": "tts-key", "secret": "tts-secret"}

        with patch("online.comprehensive_interaction.get_api_credentials", side_effect=credentials), patch(
            "online.comprehensive_interaction.build_iat_params",
            return_value={"appid": "iat-app", "api_key": "iat-key", "api_secret": "iat-secret"},
        ):
            payload = public_config()
        self.assertEqual(payload["ready"], {"iat": True, "llm": True, "tts": True})
        serialized = str(payload)
        self.assertNotIn("key-secret", serialized)
        self.assertNotIn("secret-secret", serialized)
        self.assertNotIn("iat-secret", serialized)

    def test_sentence_splitter_and_interrupt_matching(self):
        ready, remaining = take_ready_sentences("第一句。第二句还没结束")
        self.assertEqual(ready, ["第一句。"])
        self.assertEqual(remaining, "第二句还没结束")
        ready, remaining = take_ready_sentences(remaining, force=True)
        self.assertEqual(ready, ["第二句还没结束"])
        self.assertEqual(remaining, "")
        self.assertTrue(matches_interrupt("请，停 一下！", "停一下"))
        self.assertFalse(matches_interrupt("继续介绍", "停一下"))

    def test_signed_url_omits_default_port_from_signature_host(self):
        with patch("online.comprehensive_interaction.formatdate", return_value="Tue, 15 Jul 2026 04:00:00 GMT"):
            signed = _signed_ws_url("wss://example.com:443/v1/chat", "key", "secret")
        self.assertIn("host=example.com", signed)
        self.assertNotIn("example.com%3A443", signed)

    def test_long_voice_validation_error_is_converted_to_user_message(self):
        message = "'$.parameter.tts.vcn' must be one of [" + "x" * 2000 + "]"
        self.assertEqual(
            _friendly_upstream_error(message, "fallback"),
            "当前发音人未获得超拟人合成权限，请切换发音人",
        )

    def test_standard_tts_falls_back_to_basic_authorized_voice(self):
        config = normalize_config({"tts_provider": "standard", "voice": "not-allowed"})
        self.assertEqual(config["voice"], "xiaoyan")

    def test_text_turn_streams_llm_tts_and_completion_events(self):
        socketio = FakeSocketIO()
        service = ComprehensiveService(socketio, llm_factory=FakeLlm, tts_factory=FakeTts)
        service.text_turn("sid-1", {"text": "介绍一下这个能力", "turn_id": "turn-1"})
        event_types = [item[1]["event_type"] for item in socketio.events]
        self.assertIn("user_text", event_types)
        self.assertIn("llm_delta", event_types)
        self.assertIn("reply_sentence", event_types)
        self.assertIn("tts_audio_chunk", event_types)
        self.assertIn("turn_done", event_types)
        chunks = [item[1] for item in socketio.events if item[1]["event_type"] == "tts_audio_chunk"]
        self.assertTrue(chunks)
        self.assertEqual(chunks[-1]["payload"]["is_last"], True)
        self.assertEqual(service.sessions["sid-1"].history[-1]["role"], "assistant")

    def test_llm_failure_emits_stage_error(self):
        socketio = FakeSocketIO()
        service = ComprehensiveService(socketio, llm_factory=FailingLlm, tts_factory=FakeTts)
        service.text_turn("sid-2", {"text": "触发错误", "turn_id": "turn-2"})
        errors = [item[1] for item in socketio.events if item[1]["event_type"] == "error"]
        self.assertTrue(errors)
        self.assertEqual(errors[0]["payload"]["stage"], "llm")

    def test_interrupt_audio_cancels_current_turn(self):
        socketio = FakeSocketIO()
        service = ComprehensiveService(socketio, iat_factory=FakeInterruptIat)
        state = service.get_state("sid-3")
        turn = TurnState(turn_id="turn-3", trace_id="trace-3")
        state.current_turn = turn
        service._recognize_interrupt(state, b"\x00\x01" * 2000)
        self.assertTrue(turn.cancel.is_set())
        event_types = [item[1]["event_type"] for item in socketio.events]
        self.assertIn("interrupt_detected", event_types)


if __name__ == "__main__":
    unittest.main()
