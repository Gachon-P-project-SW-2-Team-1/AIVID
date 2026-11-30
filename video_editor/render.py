"""편집 계획대로 영상을 렌더링한다. 진입점은 render().

방식: 구간마다 따로 인코딩한 뒤 이어붙인다.
  - 컷이 1개든 100개든 같은 경로를 탄다. 메모리 사용량이 컷 수와 무관하다.
  - 모든 컷 지점은 프레임 격자에 맞춘다. 길이는 FFmpeg 옵션(-t, -frames:v)이 아니라
    필터 안에서 프레임 수와 샘플 수로 자른다(29.97fps에서 오디오가 잘리는 것을 막는다).
  - 중간 파일은 MOV + 무압축 PCM이다. AAC 인코딩은 마지막에 한 번만 한다
    (구간마다 AAC로 만들면 이음매마다 오디오가 21ms씩 밀린다).
  - 자막은 구간을 인코딩할 때 함께 굽는다(영상을 두 번 인코딩하지 않는다).
"""
from __future__ import annotations

import dataclasses
import json
import os
import queue
import shutil
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

from . import subtitles as subs
from .env import Environment, require_environment
from .errors import DISK, ENV, FFMPEG, INPUT, PLAN, SUBTITLE, SUBTITLE_FILTER_HINT, VideoEditorError
from .ffmpeg import RunResult, run_ffmpeg, run_simple
from .probe import MediaInfo, probe
from .timeline import SAMPLE_RATE, Chunk, Timeline, build_timeline

FADE_SECONDS = 0.008      # 이음매의 "틱" 소리를 막는 페이드 길이
FONT_ENV_VAR = "AIVID_FONTS_DIR"
_FONT_SUFFIXES = {".ttf", ".otf", ".ttc"}
# 프레임 단위로 정확하게 탐색되는 컨테이너 (ffprobe의 format_name에 들어 있는 이름)
_EXACT_SEEK_FORMATS = ("mov", "mp4", "avi", "matroska", "webm")
_DEFAULT_FONTS_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"


@dataclass
class RenderOptions:
    """렌더링 옵션. 기본값으로 충분하다."""

    crf: int = 20                    # 화질 (낮을수록 좋고 파일이 커짐, 18~28 권장)
    preset: str = "veryfast"         # libx264 속도 설정
    audio_bitrate: str = "160k"
    pad_before: float = 0.05         # 구간 앞에 붙이는 여유(초). 0이면 끔
    pad_after: float = 0.15          # 구간 뒤에 붙이는 여유(초). 0이면 끔
    keep_all_renders_whole: bool = True   # 잘라낼 대본 구간이 없으면 영상 전체를 그대로 쓴다
    burn_subtitles: bool = True      # 자막을 영상에 굽는다. False면 자막 파일만 내보낸다
    fonts_dir: str | None = None     # 자막 글꼴 폴더. 없으면 AIVID_FONTS_DIR, assets/fonts 순으로 찾는다
    workers: int = 2                 # 동시에 인코딩할 구간 수. 메모리를 그 배수만큼 쓴다
    stall_timeout: float = 120.0     # 이 시간(초) 동안 진행이 없으면 FFmpeg를 종료한다
    verify_output: bool = True       # 결과 파일을 끝까지 디코딩해서 확인한다


@dataclass
class Progress:
    """진행 상황. on_progress 콜백으로 전달된다."""

    ratio: float     # 0.0 ~ 1.0
    message: str     # 사용자에게 보여 줄 문구
    stage: str       # analyze / encode / concat / verify / done


@dataclass
class RenderOutcome:
    """render()의 결과. 실패해도 예외 대신 이 객체로 돌아온다."""

    ok: bool
    output_path: str = ""
    subtitle_paths: dict[str, str] = field(default_factory=dict)   # {"ass": 경로, "srt": 경로}
    planned_ranges: list[dict] = field(default_factory=list)       # 계획이 요청한 구간 (IoU 평가용)
    applied_ranges: list[dict] = field(default_factory=list)       # 실제로 들어간 구간
    notices: list[str] = field(default_factory=list)               # 사용자 안내 문구
    duration: float = 0.0            # 결과 영상 길이(초)
    frames: int = 0
    fps: float = 0.0
    width: int = 0
    height: int = 0
    chunk_count: int = 0
    subtitles_burned: bool = False
    elapsed: float = 0.0             # 처리 시간(초)
    user_message: str = ""           # 실패 시 사용자에게 그대로 보여 줄 문구
    error_kind: str = ""             # env / input / plan / subtitle / ffmpeg / disk
    log_path: str = ""               # 실패 시 FFmpeg 로그 파일


@dataclass
class _Target:
    """모든 구간이 맞춰야 하는 출력 규격."""

    width: int
    height: int
    fps: Fraction


# --------------------------------------------------------------------------------------
# FFmpeg 명령 만들기 (순수 함수)
# --------------------------------------------------------------------------------------

def chunk_args(chunk: Chunk, info: MediaInfo, target: _Target, options: RenderOptions,
               out_name: str, ass_name: str | None = None, fonts_name: str | None = None) -> list[str]:
    """구간 하나를 인코딩하는 FFmpeg 인자."""
    fps = target.fps
    half = Fraction(1, 2) / fps
    start = Fraction(chunk.start_frame) / fps
    # 탐색 지점을 반 프레임 앞에 둔다. 정확히 프레임 시각에 두면 소수 표기의 오차로
    # 그 프레임이 버려질 수 있다. 당긴 만큼은 필터에서 되돌린다.
    seek = max(Fraction(0), start - half)
    shift = start - seek

    args = ["-ss", f"{float(seek):.6f}", "-i", info.path]
    if not info.has_audio:
        args += ["-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo"]

    vf = []
    if shift:
        vf.append(f"setpts=PTS-{float(shift):.9f}/TB")
    vf += [
        f"fps=fps={fps.numerator}/{fps.denominator}:start_time=0:round=near",
        "tpad=stop=-1:stop_mode=clone",          # 영상이 모자라면 마지막 프레임으로 채운다
        f"trim=end_frame={chunk.frames}",
    ]
    if info.sar != 1:
        vf += ["scale=iw*sar:ih", "setsar=1"]
    if ass_name:
        vf.append(subs.burn_filter(ass_name, chunk.start_frame, fps, fonts_name))
    same_shape = abs(info.width * target.height - info.height * target.width) <= max(
        info.width, target.width) * 2
    # out_range=tv: 풀레인지(yuvj420p, MJPEG) 영상을 표준 범위로 바꾼다. 그대로 두면 결과가
    # yuvj420p가 되고, 여러 영상을 이을 때 구간마다 형식이 달라진다.
    if same_shape:
        vf.append(f"scale={target.width}:{target.height}:out_range=tv")
    else:  # 화면 비율이 다른 영상은 여백을 넣어 맞춘다
        vf += [
            f"scale={target.width}:{target.height}:force_original_aspect_ratio=decrease"
            ":force_divisible_by=2:out_range=tv",
            f"pad={target.width}:{target.height}:(ow-iw)/2:(oh-ih)/2:black",
        ]
    vf += ["setsar=1", "format=yuv420p"]

    seconds = chunk.samples / SAMPLE_RATE
    fade = min(FADE_SECONDS, seconds / 4)
    fades = [f"afade=t=in:st=0:d={fade:.6f}", f"afade=t=out:st={seconds - fade:.6f}:d={fade:.6f}"]
    if info.has_audio:
        skip = int(round(float(shift) * SAMPLE_RATE))
        af = [
            # 타임스탬프를 0으로 밀지 않는다. 오디오가 늦게 시작하면 빈 앞부분을 무음으로 채운다.
            f"aresample={SAMPLE_RATE}:async=1:first_pts=0",
            "apad",
            f"atrim=start_sample={skip}:end_sample={skip + chunk.samples}",
            "asetpts=PTS-STARTPTS",
            *fades,
        ]
        audio_map = "0:a:0"
    else:
        af = [f"atrim=end_sample={chunk.samples}"]
        audio_map = "1:a:0"

    args += [
        "-map", "0:v:0", "-map", audio_map, "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1",
        "-vf", ",".join(vf), "-af", ",".join(af),
        "-c:v", "libx264", "-crf", str(int(options.crf)), "-preset", options.preset, "-pix_fmt", "yuv420p",
        "-color_range", "tv",
        "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", "2",
        "-f", "mov", out_name,
    ]
    return args


def concat_args(list_name: str, options: RenderOptions, out_path: str) -> list[str]:
    """구간들을 이어붙이는 FFmpeg 인자. 영상은 복사하고 오디오만 AAC로 한 번 인코딩한다."""
    return [
        "-f", "concat", "-safe", "0", "-i", list_name,
        "-map", "0:v:0", "-map", "0:a:0",
        "-c:v", "copy", "-c:a", "aac", "-b:a", options.audio_bitrate, "-ar", str(SAMPLE_RATE), "-ac", "2",
        "-movflags", "+faststart", "-f", "mp4", out_path,
    ]


# --------------------------------------------------------------------------------------
# 입력 정리
# --------------------------------------------------------------------------------------

def _normalize_sources(sources: Any) -> dict[str, str]:
    if isinstance(sources, (str, os.PathLike)):
        return {"": os.fspath(sources)}
    if isinstance(sources, dict) and sources:
        out = {}
        for name, path in sources.items():
            if not isinstance(name, str) or not isinstance(path, (str, os.PathLike)):
                raise VideoEditorError(INPUT, "sources는 영상 경로이거나 {\"영상이름\": 경로} 형태여야 합니다.")
            out[name] = os.fspath(path)
        return out
    raise VideoEditorError(INPUT, "편집할 영상이 지정되지 않았습니다.")


def _needed_sources(plan: Any, sources: dict[str, str]) -> dict[str, str]:
    """계획이 실제로 쓰는 영상만 고른다. 판단할 수 없으면 전부."""
    if len(sources) == 1 or not isinstance(plan, dict) or not isinstance(plan.get("keep"), list):
        return sources
    names = [e.get("video") for e in plan["keep"] if isinstance(e, dict)]
    if not names or any(not isinstance(n, str) or n not in sources for n in names):
        return sources
    return {n: sources[n] for n in dict.fromkeys(names)}


def _normalize_subtitles(subtitles: Any, sources: dict[str, str], all_sources: dict[str, str]) -> dict[str, str]:
    """자막을 {영상이름: 경로}로 정리한다. sources는 계획이 쓰는 영상, all_sources는 넘겨받은 전체."""
    if subtitles is None or subtitles == "" or subtitles == {}:
        return {}
    if isinstance(subtitles, (str, os.PathLike)):
        if len(all_sources) > 1:
            raise VideoEditorError(
                SUBTITLE, "영상이 여러 개면 자막도 {\"영상이름\": 자막 경로} 형태로 넘겨야 합니다.")
        return {next(iter(sources)): os.fspath(subtitles)}
    if isinstance(subtitles, dict):
        out = {}
        for name, path in subtitles.items():
            if not isinstance(path, (str, os.PathLike)):
                raise VideoEditorError(SUBTITLE, f"자막 경로가 올바르지 않습니다: {name!r}")
            if name not in sources:
                if len(all_sources) == 1 and len(subtitles) == 1:
                    name = next(iter(sources))
                else:
                    continue  # 계획이 쓰지 않는 영상의 자막
            out[name] = os.fspath(path)
        return out
    raise VideoEditorError(SUBTITLE, "subtitles는 ASS 파일 경로이거나 {\"영상이름\": 경로} 형태여야 합니다.")


def _same_file(a: str | os.PathLike, b: str | os.PathLike) -> bool:
    try:
        return Path(a).expanduser().resolve() == Path(b).expanduser().resolve()
    except (OSError, RuntimeError):
        return False


def _find_fonts_dir(options: RenderOptions) -> str | None:
    for candidate in (options.fonts_dir, os.environ.get(FONT_ENV_VAR), _DEFAULT_FONTS_DIR):
        if not candidate:
            continue
        p = Path(candidate).expanduser()
        if p.is_dir() and any(f.suffix.lower() in _FONT_SUFFIXES for f in p.iterdir()):
            return str(p.resolve())
    return None


def _estimate_bytes(infos: dict[str, MediaInfo], timeline: Timeline) -> int:
    """중간 파일 + 결과 파일에 필요한 대략의 용량."""
    total = 0.0
    for c in timeline.chunks:
        rate = min(max(infos[c.video].bit_rate, 1_000_000), 50_000_000) / 8 * 1.5
        total += (c.end - c.start) * (2 * rate + 220_000)
    for name in {c.video for c in timeline.chunks}:
        if not any(key in infos[name].format_name for key in _EXACT_SEEK_FORMATS):
            total += infos[name].size_bytes  # MOV로 옮겨 담을 공간
    return int(total) + 20_000_000


# --------------------------------------------------------------------------------------
# 렌더링
# --------------------------------------------------------------------------------------

class _Job:
    def __init__(self, on_progress: Callable[[Progress], None] | None) -> None:
        self.on_progress = on_progress
        self.workdir: str | None = None
        self.part_path: str | None = None
        self.log: list[str] = []
        self._last = -1.0

    def progress(self, ratio: float, message: str, stage: str) -> None:
        if self.on_progress is None:
            return
        ratio = min(1.0, max(0.0, ratio, self._last if stage != "done" else 0.0))
        self._last = ratio
        try:
            self.on_progress(Progress(ratio, message, stage))
        except Exception:
            pass  # 화면 갱신 실패 때문에 렌더링을 멈추지 않는다

    def record(self, result: RunResult) -> None:
        self.log.append(f"$ {result.command}\n(종료 코드 {result.returncode})\n{result.stderr}\n")

    def cleanup(self) -> None:
        if self.part_path:
            try:
                os.remove(self.part_path)
            except OSError:
                pass
        if self.workdir:
            shutil.rmtree(self.workdir, ignore_errors=True)


def _ffmpeg_error(result: RunResult, what: str) -> VideoEditorError:
    text = result.stderr
    if "No space left on device" in text or "Disk quota exceeded" in text:
        return VideoEditorError(DISK, "디스크 공간이 부족해서 렌더링을 끝내지 못했습니다.", text)
    if result.stalled:
        return VideoEditorError(FFMPEG, f"{what} 중 FFmpeg가 응답하지 않아 중단했습니다.", text)
    if result.cancelled:
        return VideoEditorError(FFMPEG, f"{what}이(가) 중단되었습니다.", text)
    last = next((line.strip() for line in reversed(text.splitlines()) if line.strip()), "")
    return VideoEditorError(FFMPEG, f"{what}에 실패했습니다." + (f" ({last[:200]})" if last else ""), text)


def _stream_facts(env: Environment, path: str, cwd: str | None = None) -> dict[str, dict]:
    """파일의 영상/오디오 스트림 정보를 {"video": {...}, "audio": {...}}로 돌려준다."""
    code, out, err = run_simple([
        env.ffprobe, "-v", "error", "-count_packets", "-show_entries",
        "stream=codec_type,codec_name,pix_fmt,nb_read_packets,duration_ts,time_base,width,height",
        "-of", "json", path if cwd is None else os.path.join(cwd, path),
    ])
    if code != 0:
        raise VideoEditorError(FFMPEG, "인코딩 결과를 확인할 수 없습니다.", err)
    facts: dict[str, dict] = {}
    for s in json.loads(out.decode("utf-8", "replace") or "{}").get("streams", []):
        facts.setdefault(s.get("codec_type", ""), s)
    return facts


def _encode_chunks(job: _Job, env: Environment, timeline: Timeline, infos: dict[str, MediaInfo],
                   target: _Target, options: RenderOptions, ass_names: dict[str, str],
                   fonts_name: str | None) -> list[str]:
    assert job.workdir is not None
    workdir = job.workdir
    total = timeline.total_frames
    names = [f"chunk_{c.index:05d}.mov" for c in timeline.chunks]
    events: queue.Queue[tuple[int, int]] = queue.Queue()
    cancel = threading.Event()
    done_frames = [0] * len(names)
    finished = 0

    def work(chunk: Chunk) -> RunResult:
        if cancel.is_set():  # 다른 구간이 이미 실패했으면 시작하지 않는다
            raise _ChunkFailed(RunResult(False, -1, cancelled=True))
        args = chunk_args(chunk, infos[chunk.video], target, options, names[chunk.index],
                          ass_names.get(chunk.video), fonts_name)
        result = run_ffmpeg(env.ffmpeg, args, cwd=workdir, cancel=cancel,
                            stall_timeout=options.stall_timeout,
                            on_frame=lambda n: events.put((chunk.index, n)))
        if not result.ok:
            cancel.set()  # 남은 구간이 시작되지 않게 바로 알린다
            raise _ChunkFailed(result)
        facts = _stream_facts(env, names[chunk.index], workdir)
        frames = int(facts.get("video", {}).get("nb_read_packets") or -1)
        samples = int(facts.get("audio", {}).get("duration_ts") or -1)
        if frames != chunk.frames or samples != chunk.samples:
            # 하나라도 다르면 뒤의 모든 자막과 소리가 밀린다
            result.stderr += (f"\n구간 {chunk.index}: 프레임 {frames}/{chunk.frames}, "
                              f"샘플 {samples}/{chunk.samples}")
            result.ok = False
            cancel.set()
            raise _ChunkFailed(result)
        return result

    def report() -> None:
        while True:
            try:
                index, n = events.get_nowait()
            except queue.Empty:
                break
            done_frames[index] = max(done_frames[index], min(n, timeline.chunks[index].frames))
        ratio = sum(done_frames) / total if total else 1.0
        job.progress(0.03 + 0.87 * ratio, f"구간 인코딩 중 ({finished}/{len(names)})", "encode")

    failure: VideoEditorError | None = None
    pool = ThreadPoolExecutor(max_workers=max(1, min(int(options.workers), 8)))
    try:
        pending = {pool.submit(work, c): c for c in timeline.chunks}
        lookup = dict(pending)
        waiting = set(pending)
        while waiting:
            done, waiting = wait(waiting, timeout=0.2, return_when=FIRST_COMPLETED)
            for f in done:
                chunk = lookup[f]
                error = f.exception()
                if error is None:
                    job.record(f.result())
                    done_frames[chunk.index] = chunk.frames
                    finished += 1
                    continue
                cancel.set()
                if isinstance(error, _ChunkFailed):
                    job.record(error.result)
                    if failure is None and not error.result.cancelled:
                        failure = _ffmpeg_error(error.result, f"구간 {chunk.index + 1} 인코딩")
                elif failure is None:
                    failure = error if isinstance(error, VideoEditorError) else VideoEditorError(
                        FFMPEG, "구간 인코딩 중 오류가 발생했습니다.", repr(error))
            report()
    finally:
        cancel.set()  # 예외로 빠져나갈 때 남은 FFmpeg를 종료한다
        pool.shutdown(wait=True, cancel_futures=True)
    if failure is not None:
        raise failure
    return names


class _ChunkFailed(Exception):
    def __init__(self, result: RunResult) -> None:
        super().__init__("chunk failed")
        self.result = result


def _render(job: _Job, plan: Any, sources: Any, transcript: Any, subtitles: Any,
            output: str | os.PathLike, options: RenderOptions) -> RenderOutcome:
    env = require_environment()
    job.progress(0.0, "영상 분석 중", "analyze")

    # 영상 분석
    all_sources = _normalize_sources(sources)
    used_sources = _needed_sources(plan, all_sources)
    infos = {name: probe(path) for name, path in used_sources.items()}

    if not isinstance(output, (str, os.PathLike)):
        raise VideoEditorError(PLAN, "결과 파일 경로(output)가 올바르지 않습니다.")
    out_path = Path(output).expanduser()
    if out_path.suffix.lower() != ".mp4":
        raise VideoEditorError(PLAN, "결과 파일 이름은 .mp4로 끝나야 합니다.")
    out_path = out_path.resolve()
    for path in all_sources.values():  # 계획이 쓰지 않는 영상도 덮어쓰면 안 된다
        if _same_file(path, out_path):
            raise VideoEditorError(PLAN, "결과 파일이 원본 영상과 같은 파일입니다. 다른 이름을 지정하세요.")

    if transcript is not None and not (
        isinstance(transcript, list) and all(
            isinstance(s, dict) and isinstance(s.get("id"), int)
            and isinstance(s.get("start"), (int, float)) and isinstance(s.get("end"), (int, float))
            for s in transcript)
    ):
        raise VideoEditorError(PLAN, "대본 형식이 올바르지 않습니다. generate_plan에 넘긴 대본을 그대로 넘기세요.")

    # 출력 규격은 처음 재생되는 영상을 따른다
    first_name = next(iter(infos))
    keep = plan.get("keep") if isinstance(plan, dict) else None
    if isinstance(keep, list) and keep and isinstance(keep[0], dict):
        wanted = keep[0].get("video")
        if isinstance(wanted, str) and wanted in infos:
            first_name = wanted
    first = infos[first_name]
    target = _Target(first.width, first.height, first.fps)

    # 타임라인
    timeline = build_timeline(
        plan, {name: info.duration for name, info in infos.items()}, target.fps, transcript,
        pad_before=max(0.0, options.pad_before), pad_after=max(0.0, options.pad_after),
        keep_all_renders_whole=options.keep_all_renders_whole,
    )
    notices = list(timeline.notices)
    if not transcript and isinstance(keep, list) and any(isinstance(e, dict) and "from_seg" in e for e in keep):
        notices.append("대본 없이 렌더링해서 이어진 구간의 병합과 앞뒤 여유가 적용되지 않았습니다.")
    used_names = list(dict.fromkeys(c.video for c in timeline.chunks))
    for name in used_names:
        info = infos[name]
        label = f"{name}: " if len(used_names) > 1 else ""
        if info.is_vfr:
            notices.append(f"{label}가변 프레임레이트 영상을 {float(target.fps):.5g}fps 고정으로 변환했습니다.")
        elif info.fps != target.fps:
            notices.append(f"{label}프레임레이트를 {float(target.fps):.5g}fps로 맞췄습니다.")
        if not info.has_audio:
            notices.append(f"{label}오디오가 없는 영상이라 무음 트랙을 넣었습니다.")
        if info.is_hdr:
            notices.append(f"{label}HDR(10bit) 영상은 일반 색 영역으로 변환되어 색이 바래 보일 수 있습니다.")
        if (info.width, info.height) != (target.width, target.height):
            notices.append(f"{label}해상도가 달라 {target.width}x{target.height}에 맞췄습니다.")

    # 자막
    ass_files: list[subs.AssFile] = []
    if isinstance(subtitles, dict) and len(all_sources) > 1:
        unknown = [str(n) for n in subtitles if n not in all_sources]
        if unknown:
            notices.append("영상 이름과 맞지 않는 자막은 사용하지 않았습니다: " + ", ".join(unknown))
    for name, path in _normalize_subtitles(subtitles, used_sources, all_sources).items():
        if name not in used_names:
            continue
        if not os.path.isfile(path):
            notices.append(f"자막 파일이 없어 자막 없이 렌더링했습니다: {Path(path).name}")
            continue
        ass = subs.load_ass(path, name)
        if not ass.dialogues:
            notices.append(f"자막 파일에 자막이 없어 자막 없이 렌더링했습니다: {Path(path).name}")
            continue
        ass_files.append(ass)
    events = subs.remap(ass_files, timeline) if ass_files else []
    burn = bool(ass_files) and options.burn_subtitles
    if burn and not env.has_subtitles:
        raise VideoEditorError(ENV, SUBTITLE_FILTER_HINT)

    # 작업 폴더와 디스크 공간
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        job.workdir = tempfile.mkdtemp(prefix=".aivid_render_", dir=str(out_path.parent))
    except OSError as e:
        raise VideoEditorError(DISK, f"결과를 저장할 폴더에 쓸 수 없습니다: {out_path.parent} ({e.strerror})") from None
    needed = _estimate_bytes(infos, timeline)
    free = shutil.disk_usage(job.workdir).free
    if free < needed:
        raise VideoEditorError(
            DISK, f"디스크 공간이 부족합니다. 약 {needed / 1e6:.0f}MB가 필요한데 {free / 1e6:.0f}MB만 남아 있습니다.")

    ass_names: dict[str, str] = {}
    fonts_name = None
    if burn:
        for i, ass in enumerate(ass_files):
            ass_names[ass.video] = f"subs_{i}.ass"
            shutil.copyfile(ass.path, os.path.join(job.workdir, ass_names[ass.video]))
        fonts_dir = _find_fonts_dir(options)
        if fonts_dir:
            fonts_name = "fonts"
            link = os.path.join(job.workdir, fonts_name)
            try:
                os.symlink(fonts_dir, link, target_is_directory=True)
            except OSError:
                shutil.copytree(fonts_dir, link)
        elif options.fonts_dir:
            notices.append(f"글꼴 폴더에 글꼴이 없어 시스템 글꼴을 사용했습니다: {options.fonts_dir}")

    # 탐색이 부정확한 컨테이너(MPEG-TS 등)는 먼저 MOV로 옮겨 담는다(재인코딩 없음).
    # 그대로 자르면 구간 앞부분이 다음 키프레임이 올 때까지 멈춘 화면으로 나온다.
    for i, name in enumerate(used_names):
        info = infos[name]
        if any(key in info.format_name for key in _EXACT_SEEK_FORMATS):
            continue
        job.progress(0.01, "영상 준비 중", "analyze")
        remuxed = f"source_{i}.mov"
        result = run_ffmpeg(env.ffmpeg, ["-i", info.path, "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
                                         "-c", "copy", "-f", "mov", remuxed],
                            cwd=job.workdir, stall_timeout=options.stall_timeout)
        job.record(result)
        if not result.ok:
            if "No space left on device" in result.stderr:
                raise _ffmpeg_error(result, "영상 준비")
            raise VideoEditorError(
                INPUT, f"지원하지 않는 영상 형식입니다: {Path(info.path).name}. MP4, MOV, AVI 파일을 사용하세요.",
                result.stderr)
        infos[name] = dataclasses.replace(info, path=os.path.join(job.workdir, remuxed))

    # 구간 인코딩
    names = _encode_chunks(job, env, timeline, infos, target, options, ass_names, fonts_name)

    # 이어붙이기
    job.progress(0.90, "구간을 이어붙이는 중", "concat")
    with open(os.path.join(job.workdir, "list.txt"), "w", encoding="utf-8") as f:
        f.writelines(f"file '{n}'\n" for n in names)
    job.part_path = str(out_path) + ".part"
    result = run_ffmpeg(env.ffmpeg, concat_args("list.txt", options, job.part_path),
                        cwd=job.workdir, stall_timeout=options.stall_timeout)
    job.record(result)
    if not result.ok:
        raise _ffmpeg_error(result, "이어붙이기")

    # 결과 검증
    job.progress(0.95, "결과 확인 중", "verify")
    facts = _stream_facts(env, job.part_path)
    video, audio = facts.get("video", {}), facts.get("audio", {})
    problems = []
    if int(video.get("nb_read_packets") or -1) != timeline.total_frames:
        problems.append(f"프레임 수 {video.get('nb_read_packets')} (기대 {timeline.total_frames})")
    if video.get("codec_name") != "h264" or video.get("pix_fmt") != "yuv420p":
        problems.append(f"영상 형식 {video.get('codec_name')}/{video.get('pix_fmt')}")
    if audio.get("codec_name") != "aac":
        problems.append(f"오디오 형식 {audio.get('codec_name')}")
    if not problems and options.verify_output:
        check = run_ffmpeg(env.ffmpeg, ["-xerror", "-i", job.part_path, "-f", "null", "-"],
                           stall_timeout=options.stall_timeout)
        job.record(check)
        if not check.ok or check.stderr.strip():
            problems.append("끝까지 재생되지 않음")
    if problems:
        raise VideoEditorError(FFMPEG, "결과 영상이 올바르게 만들어지지 않았습니다: " + ", ".join(problems),
                               "\n".join(problems))

    # 자막 파일은 결과 영상이 확정된 뒤에 내보낸다
    subtitle_paths: dict[str, str] = {}
    if ass_files:
        ass_out, srt_out = out_path.with_suffix(".ass"), out_path.with_suffix(".srt")
        inputs = [a.path for a in ass_files] + list(all_sources.values())
        if any(_same_file(p, o) for p in inputs for o in (ass_out, srt_out)):
            # 받은 원본 시간 기준 자막을 덮어쓰지 않는다
            ass_out, srt_out = out_path.with_suffix(".edited.ass"), out_path.with_suffix(".edited.srt")
        try:
            subs.write_ass(events, ass_files, ass_out)
            subs.write_srt(events, srt_out)
        except OSError as e:
            raise VideoEditorError(DISK, f"자막 파일을 저장할 수 없습니다: {e.strerror}") from None
        subtitle_paths = {"ass": str(ass_out), "srt": str(srt_out)}
        if len(ass_files) > 1:
            notices.append("내보낸 ASS 파일의 스타일은 첫 번째 영상의 자막 파일을 따릅니다.")
        if not events:
            notices.append("남긴 구간에 해당하는 자막이 없습니다.")
        if not options.burn_subtitles:
            notices.append("자막은 영상에 넣지 않고 파일로만 저장했습니다.")

    try:
        os.replace(job.part_path, out_path)
    except OSError as e:
        raise VideoEditorError(DISK, f"결과 파일을 저장할 수 없습니다: {out_path} ({e.strerror})") from None
    job.part_path = None

    return RenderOutcome(
        ok=True, output_path=str(out_path), subtitle_paths=subtitle_paths,
        planned_ranges=timeline.planned_ranges, applied_ranges=timeline.applied_ranges,
        notices=notices, duration=timeline.duration, frames=timeline.total_frames,
        fps=float(target.fps), width=target.width, height=target.height,
        chunk_count=len(timeline.chunks), subtitles_burned=burn,
    )


def _write_log(job: _Job, output: Any, detail: str) -> str:
    text = "\n".join(job.log) + (f"\n{detail}\n" if detail else "")
    if not text.strip():
        return ""
    try:
        path = Path(os.fspath(output)).expanduser().resolve().with_suffix(".render.log")
        path.write_text(text, encoding="utf-8")
    except (OSError, TypeError, ValueError):
        return ""
    return str(path)


def render(
    plan: dict,
    sources: str | os.PathLike | dict[str, str],
    transcript: list[dict] | None = None,
    subtitles: str | os.PathLike | dict[str, str] | None = None,
    output: str | os.PathLike = "result.mp4",
    options: RenderOptions | None = None,
    on_progress: Callable[[Progress], None] | None = None,
) -> RenderOutcome:
    """편집 계획대로 영상을 만든다. 예외를 던지지 않고 항상 RenderOutcome을 돌려준다.

    plan:       llm_planner의 out.plan 그대로
    sources:    영상 경로. 영상이 여러 개면 {"영상이름": 경로} (이름은 merge_transcripts에 쓴 것과 같게)
    transcript: generate_plan에 넘긴 것과 같은 대본. 넘기면 구간 병합과 여유 구간이 정확해진다
    subtitles:  ASS 자막 파일(시간은 원본 영상 기준). 영상이 여러 개면 {"영상이름": 경로}
    output:     결과 파일(.mp4). 자막이 있으면 같은 이름의 .ass, .srt도 함께 저장한다
    on_progress: 진행 상황 콜백. render()를 호출한 스레드에서만 불린다
    """
    started = time.monotonic()
    job = _Job(on_progress)
    try:
        outcome = _render(job, plan, sources, transcript, subtitles, output, options or RenderOptions())
        outcome.elapsed = time.monotonic() - started
        job.progress(1.0, "완료", "done")
        return outcome
    except VideoEditorError as e:
        log_path = _write_log(job, output, e.detail) if e.kind == FFMPEG else ""
        message = e.user_message + (f"\n자세한 내용: {log_path}" if log_path else "")
        return RenderOutcome(ok=False, user_message=message, error_kind=e.kind, log_path=log_path,
                             elapsed=time.monotonic() - started)
    except Exception as e:  # 예상하지 못한 오류도 결과 객체로 돌려준다
        log_path = _write_log(job, output, repr(e))
        return RenderOutcome(
            ok=False, error_kind=FFMPEG, log_path=log_path, elapsed=time.monotonic() - started,
            user_message=f"렌더링 중 예상하지 못한 오류가 발생했습니다: {type(e).__name__}: {e}")
    finally:
        job.cleanup()
