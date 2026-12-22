"""从模型输出中取出 JSON 对象：容忍代码围栏和前后多余文字。"""
from __future__ import annotations

import json


def extract_json(text: str) -> dict:
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("输出中没有 JSON 对象")
