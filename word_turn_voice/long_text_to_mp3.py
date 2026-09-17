"""Convert a UTF-8 long-form text file to MP3 with sentence-level synthesis."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import lameenc
import numpy as np

import gui
import main


def split_paragraphs(text: str) -> list[list[str]]:
    paragraphs = []
    for paragraph in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        sentences, remainder = main.split_sentences(paragraph, flush=True)
        if remainder.strip():
            sentences.append(remainder.strip())
        if sentences:
            paragraphs.append(sentences)
    return paragraphs


def load_voice_config(voice: str | None, speed: float | None) -> tuple[str, dict]:
    config = main.load_config()
    dist_config = main.ROOT / "dist" / "word_turn_voice" / "config.json"
    saved_voice = "女声-苏映雪"
    if dist_config.exists():
        saved = json.loads(dist_config.read_text(encoding="utf-8"))
        saved_voice = saved.get("ui", {}).get("voice", saved_voice)
        if speed is None:
            speed = float(saved.get("tts", {}).get("speed", config["tts"].get("speed", 0.85)))
    selected_voice = voice or saved_voice
    if selected_voice == "女声-姑娘":
        selected_voice = "男声-姑娘"
    if selected_voice not in gui.VOICES:
        raise ValueError(f"未知音色: {selected_voice}；可选: {', '.join(gui.VOICES)}")
    tts_config = dict(config["tts"])
    tts_config.update(gui.VOICES[selected_voice])
    tts_config["speed"] = speed if speed is not None else float(tts_config.get("speed", 0.85))
    return selected_voice, tts_config


def convert(input_path: Path, output_path: Path, voice: str | None, speed: float | None) -> None:
    selected_voice, config = load_voice_config(voice, speed)
    backend = main.SherpaOnnxBackend(config)
    paragraphs = split_paragraphs(input_path.read_text(encoding="utf-8-sig"))
    if not paragraphs:
        raise ValueError("输入文件没有可合成的文字")

    sample_rate = None
    parts = []
    sentence_pause_ms = 260
    paragraph_pause_ms = 650
    total_sentences = sum(len(p) for p in paragraphs)
    completed = 0
    for paragraph in paragraphs:
        for index, sentence in enumerate(paragraph):
            samples, current_rate = backend.generate_audio(sentence)
            if sample_rate is None:
                sample_rate = current_rate
                parts.append(np.zeros(round(sample_rate * backend._leading_silence_ms / 1000), dtype=np.float32))
            elif current_rate != sample_rate:
                samples = backend._resample(samples, current_rate, sample_rate)
            parts.append(samples)
            pause_ms = paragraph_pause_ms if index == len(paragraph) - 1 else sentence_pause_ms
            parts.append(np.zeros(round(sample_rate * pause_ms / 1000), dtype=np.float32))
            completed += 1
            print(f"[{completed}/{total_sentences}] {sentence[:36]}", flush=True)

    parts.append(np.zeros(round(sample_rate * backend._trailing_silence_ms / 1000), dtype=np.float32))
    samples = np.concatenate(parts)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    encoder = lameenc.Encoder()
    encoder.set_bit_rate(128)
    encoder.set_in_sample_rate(sample_rate)
    encoder.set_channels(1)
    encoder.set_quality(2)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(encoder.encode(pcm) + encoder.flush())
    duration = len(samples) / sample_rate
    print(f"完成: {output_path.resolve()}")
    print(f"音色: {selected_voice}，语速: {config['speed']:.2f}x，时长约: {duration / 60:.1f} 分钟")


def cli() -> int:
    parser = argparse.ArgumentParser(description="UTF-8 长文本转本地 MP3")
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--voice", choices=list(gui.VOICES))
    parser.add_argument("--speed", type=float)
    args = parser.parse_args()
    convert(args.input, args.output, args.voice, args.speed)
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
