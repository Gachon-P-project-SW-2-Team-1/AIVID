"""Local Whisper transcription on the original media timeline."""

import argparse
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import wave

from video_editor import VideoEditorError, extract_audio, probe


class TranscriptionError(RuntimeError):
    """A transcription failure that can be shown to the user."""


def load_model(model_name="small"):
    from faster_whisper import WhisperModel

    return WhisperModel(model_name, device="cpu", compute_type="int8")


def _transcribe_segments(path, model, language):
    import numpy as np

    try:
        video = probe(Path(path).expanduser().resolve())
    except VideoEditorError as exc:
        raise TranscriptionError(exc.user_message) from exc

    with TemporaryDirectory(prefix="aivid-stt-") as folder:
        audio = Path(folder) / "audio.wav"
        outcome = extract_audio(video.path, audio)
        if not outcome.ok:
            raise TranscriptionError(outcome.user_message)

        with wave.open(outcome.output_path) as wav:
            sample_rate = wav.getframerate()
            frame_count = min(wav.getnframes(), int(video.duration * sample_rate))
            pcm = wav.readframes(frame_count)

    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    duration = len(samples) / sample_rate

    segments = []
    if duration:
        predictions, _ = model.transcribe(
            samples, language=language, vad_filter=True, word_timestamps=True,
            condition_on_previous_text=False,
        )
        previous_end = 0.0
        for prediction in predictions:
            content = prediction.text.strip()
            if not content or not all(map(math.isfinite, (prediction.start, prediction.end))):
                continue
            start = max(previous_end, prediction.start)
            end = min(duration, prediction.end)
            if start < end:
                segments.append({
                    "id": len(segments) + 1,
                    "start": start,
                    "end": end,
                    "text": content,
                })
                previous_end = end

    return segments


def transcribe_segments(path, model, language="ko"):
    """Return LLM-ready segments with timestamps in original video seconds."""
    segments = _transcribe_segments(path, model, language)
    if not segments:
        raise TranscriptionError("인식된 발화가 없습니다. 음량과 배경 소음을 확인하세요.")
    return segments


def transcribe_video(path, model, language="ko"):
    """Return the transcript in the format expected by the existing UI."""
    segments = _transcribe_segments(path, model, language)
    return {
        "language": language,
        "segments": [
            {"start": segment["start"], "end": segment["end"], "text": segment["text"]}
            for segment in segments
        ],
    }


def transcript_json(result):
    return json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)


def main():
    parser = argparse.ArgumentParser(description="영상의 한국어 음성을 로컬에서 전사합니다.")
    parser.add_argument("video", type=Path)
    parser.add_argument("--model", default="small", help="Whisper 모델 이름 또는 로컬 모델 경로")
    args = parser.parse_args()
    try:
        result = transcribe_segments(args.video, load_model(args.model))
    except (ImportError, OSError, RuntimeError, ValueError, wave.Error, EOFError) as exc:
        parser.exit(1, f"STT 오류: {exc}\n")
    print(transcript_json(result))


if __name__ == "__main__":
    main()
