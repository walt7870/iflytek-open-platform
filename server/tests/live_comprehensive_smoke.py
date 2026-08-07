#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""对运行中的综合体验执行真实 PCM -> IAT -> LLM -> TTS 烟测。"""

import argparse
import base64
import json
import os
import threading
import time
import uuid

import requests
import socketio


NAMESPACE = "/comprehensive"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8011")
    parser.add_argument("--audio", required=True, help="16kHz / mono / PCM16LE 文件")
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args()

    config_response = requests.get(
        f"{args.base_url}/kfpt/api/comprehensive/config", timeout=10
    )
    config_response.raise_for_status()
    config_payload = config_response.json()
    if not all(config_payload["ready"].values()):
        raise RuntimeError(f"综合能力未全部就绪：{config_payload['ready']}")

    with open(args.audio, "rb") as audio_file:
        pcm = audio_file.read()
    if not pcm:
        raise RuntimeError("测试 PCM 为空")

    client = socketio.Client(reconnection=False, request_timeout=20)
    finished = threading.Event()
    events = []

    @client.on("comprehensive_event", namespace=NAMESPACE)
    def on_event(event):
        events.append(event)
        if event.get("event_type") in {"turn_done", "turn_cancelled"}:
            finished.set()
        if event.get("event_type") == "error":
            finished.set()

    client.connect(
        args.base_url,
        socketio_path="kfpt/socket.io",
        namespaces=[NAMESPACE],
        transports=["websocket", "polling"],
        wait_timeout=20,
    )
    try:
        config = config_payload["defaults"]
        client.emit("comprehensive_session_start", {"config": config}, namespace=NAMESPACE)
        turn_id = f"smoke-{uuid.uuid4()}"
        client.emit(
            "comprehensive_audio_start",
            {"turn_id": turn_id, "trace_id": turn_id, "config": config},
            namespace=NAMESPACE,
        )
        for offset in range(0, len(pcm), 1280):
            client.emit(
                "comprehensive_audio_chunk",
                {
                    "turn_id": turn_id,
                    "audio": base64.b64encode(pcm[offset:offset + 1280]).decode(),
                },
                namespace=NAMESPACE,
            )
            time.sleep(0.02)
        client.emit(
            "comprehensive_audio_end", {"turn_id": turn_id}, namespace=NAMESPACE
        )
        if not finished.wait(args.timeout):
            raise TimeoutError("综合语音链路烟测超时")
    finally:
        client.disconnect()

    errors = [event for event in events if event.get("event_type") == "error"]
    if errors:
        raise RuntimeError(
            "综合语音链路返回错误："
            + "; ".join(str(event.get("payload", {}).get("message")) for event in errors)
        )
    event_types = {event.get("event_type") for event in events}
    required = {"asr_final", "llm_delta", "tts_audio_chunk", "turn_done"}
    missing = sorted(required - event_types)
    if missing:
        raise RuntimeError(f"综合语音链路缺少事件：{missing}")

    asr_text = next(
        event["payload"].get("text", "")
        for event in events
        if event.get("event_type") == "asr_final"
    )
    turn_done = next(
        event for event in reversed(events) if event.get("event_type") == "turn_done"
    )
    summary = {
        "audio_file": os.path.basename(args.audio),
        "audio_bytes": len(pcm),
        "asr_text": asr_text,
        "llm_delta_count": sum(
            1 for event in events if event.get("event_type") == "llm_delta"
        ),
        "tts_audio_chunk_count": sum(
            1 for event in events if event.get("event_type") == "tts_audio_chunk"
        ),
        "total_ms": turn_done.get("payload", {}).get("total_ms"),
    }
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
