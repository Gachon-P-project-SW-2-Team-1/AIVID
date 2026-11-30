"""명령행 도구. UI, STT, LLM 없이 영상 편집 부분만 실행·평가할 때 쓴다.

  python -m video_editor check
  python -m video_editor probe in.mp4
  python -m video_editor audio in.mp4 -o audio.wav
  python -m video_editor render --video in.mp4 --plan plan.json --transcript t.json -o out.mp4
  python -m video_editor render --video in.mp4 --keep 3-15 -o out.mp4
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from . import RenderOptions, check_environment, extract_audio, probe, render
from .errors import VideoEditorError


def _load_json(path: str, what: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except OSError as e:
        sys.exit(f"{what} 파일을 읽을 수 없습니다: {path} ({e.strerror})")
    except ValueError as e:
        sys.exit(f"{what} 파일이 JSON이 아닙니다: {path} ({e})")


def _named(values: list[str], what: str) -> dict[str, str] | str:
    """"이름=경로" 목록 → 딕셔너리. 이름 없이 하나만 주면 경로 문자열."""
    if len(values) == 1 and "=" not in values[0]:
        return values[0]
    out = {}
    for v in values:
        name, sep, path = v.partition("=")
        if not sep or not name or not path:
            sys.exit(f"{what}이(가) 여러 개면 '이름=경로' 형태로 지정하세요: {v}")
        out[name] = path
    return out


def _keep_plan(specs: list[str]) -> dict:
    keep = []
    for spec in specs:
        start, sep, end = spec.partition("-")
        try:
            keep.append({"start": float(start), "end": float(end)})
        except ValueError:
            sys.exit(f"--keep은 '시작-끝'(초) 형태로 지정하세요: {spec}")
        if not sep:
            sys.exit(f"--keep은 '시작-끝'(초) 형태로 지정하세요: {spec}")
    return {"version": "1.0", "keep": keep}


def _cmd_check(args: argparse.Namespace) -> int:
    env = check_environment()
    if args.json:
        print(json.dumps(asdict(env), ensure_ascii=False, indent=2))
        return 0 if env.ok else 1
    if not env.ok:
        print(env.user_message)
        return 1
    print(f"FFmpeg {env.version}: {env.ffmpeg}")
    print(f"ffprobe: {env.ffprobe}")
    print("컷 편집: 가능")
    print("자막 번인: " + ("가능" if env.has_subtitles else "불가 (이 FFmpeg에 자막 필터가 없음. brew install ffmpeg-full)"))
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    try:
        info = probe(args.video)
    except VideoEditorError as e:
        print(e.user_message, file=sys.stderr)
        return 1
    data = asdict(info)
    data["fps"] = f"{info.fps.numerator}/{info.fps.denominator}"
    data["sar"] = f"{info.sar.numerator}/{info.sar.denominator}"
    data["total_frames"] = info.total_frames
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def _cmd_audio(args: argparse.Namespace) -> int:
    out = extract_audio(args.video, args.output, sample_rate=args.rate)
    if not out.ok:
        print(out.user_message, file=sys.stderr)
        return 1
    print(f"{out.output_path} ({out.duration:.2f}초, {out.sample_rate}Hz 모노)")
    return 0


def _cmd_render(args: argparse.Namespace) -> int:
    if bool(args.plan) == bool(args.keep):
        sys.exit("--plan과 --keep 중 하나를 지정하세요.")
    plan = _load_json(args.plan, "편집 계획") if args.plan else _keep_plan(args.keep)
    transcript = _load_json(args.transcript, "대본") if args.transcript else None
    options = RenderOptions(crf=args.crf, preset=args.preset, workers=args.workers,
                            burn_subtitles=not args.no_burn, fonts_dir=args.fonts_dir,
                            keep_all_renders_whole=not args.no_whole)
    if args.no_pad:
        options.pad_before = options.pad_after = 0.0

    def show(p) -> None:
        if not args.json and sys.stderr.isatty():
            print(f"\r{p.ratio * 100:5.1f}%  {p.message}        ", end="", file=sys.stderr, flush=True)

    out = render(plan, _named(args.video, "영상"), transcript=transcript,
                 subtitles=_named(args.subtitles, "자막") if args.subtitles else None,
                 output=args.output, options=options, on_progress=show)
    if not args.json and sys.stderr.isatty():
        print(file=sys.stderr)
    if args.json:
        print(json.dumps(asdict(out), ensure_ascii=False, indent=2))
        return 0 if out.ok else 1
    if not out.ok:
        print(f"[{out.error_kind}] {out.user_message}", file=sys.stderr)
        return 1
    print(f"{out.output_path}")
    print(f"  {out.duration:.2f}초, {out.width}x{out.height}, {out.fps:.5g}fps, "
          f"구간 {out.chunk_count}개, 처리 {out.elapsed:.1f}초")
    for kind, path in out.subtitle_paths.items():
        print(f"  자막({kind}): {path}")
    for line in out.notices:
        print(f"  안내: {line}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m video_editor", description="AIVID 영상 편집 도구")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="FFmpeg 설치 상태 점검")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_check)

    p = sub.add_parser("probe", help="영상 정보 출력")
    p.add_argument("video")
    p.set_defaults(func=_cmd_probe)

    p = sub.add_parser("audio", help="STT용 오디오(WAV) 추출")
    p.add_argument("video")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--rate", type=int, default=16000)
    p.set_defaults(func=_cmd_audio)

    p = sub.add_parser("render", help="편집 계획대로 렌더링")
    p.add_argument("--video", action="append", required=True, metavar="경로 또는 이름=경로",
                   help="영상. 여러 개면 이름=경로 형태로 반복")
    p.add_argument("--plan", help="편집 계획 JSON (llm_planner의 out.plan)")
    p.add_argument("--keep", action="append", metavar="시작-끝", help="계획 없이 남길 구간을 초로 직접 지정. 반복 가능")
    p.add_argument("--transcript", help="대본 JSON")
    p.add_argument("--subtitles", action="append", metavar="경로 또는 이름=경로", help="ASS 자막 (원본 시간 기준)")
    p.add_argument("-o", "--output", default="result.mp4")
    p.add_argument("--crf", type=int, default=20)
    p.add_argument("--preset", default="veryfast")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--fonts-dir")
    p.add_argument("--no-pad", action="store_true", help="구간 앞뒤 여유를 넣지 않음")
    p.add_argument("--no-burn", action="store_true", help="자막을 영상에 굽지 않고 파일로만 저장")
    p.add_argument("--no-whole", action="store_true", help="모든 대본 구간을 유지해도 구간 사이를 잘라냄")
    p.add_argument("--json", action="store_true", help="결과를 JSON으로 출력")
    p.set_defaults(func=_cmd_render)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
