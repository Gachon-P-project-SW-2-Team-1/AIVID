"""FFmpeg 실행기.

- 명령은 항상 인자 리스트로 실행한다(shell 사용 안 함). 파일 이름에 공백·한글·따옴표가 있어도 안전하다.
- `-progress pipe:1`로 진행 상황을 읽는다.
- 일정 시간 진행(프레임 수, 출력 시간, 출력 크기의 변화)이 없으면 프로세스를 종료한다.
- 중단 신호(cancel)가 오면 프로세스를 종료한다.
- stderr는 파일로 받아 끝부분만 돌려준다(파이프가 막혀 멈추는 일을 피한다).
"""
from __future__ import annotations

import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Callable

STDERR_TAIL = 4000  # 돌려줄 stderr 길이(문자)


@dataclass
class RunResult:
    ok: bool
    returncode: int
    stderr: str = ""          # stderr 끝부분
    stalled: bool = False     # 진행이 없어 종료함
    cancelled: bool = False   # 중단 신호로 종료함
    command: str = ""         # 로그용


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except (subprocess.TimeoutExpired, OSError):
        pass


def run_ffmpeg(
    ffmpeg: str,
    args: list[str],
    *,
    cwd: str | None = None,
    on_frame: Callable[[int], None] | None = None,
    stall_timeout: float = 120.0,
    cancel: threading.Event | None = None,
) -> RunResult:
    """FFmpeg를 실행하고 끝날 때까지 기다린다. 예외를 던지지 않는다.

    args: 실행 파일 이름을 뺀 인자. 공통 옵션(-y, -progress 등)은 여기서 붙인다.
    on_frame: 지금까지 인코딩한 프레임 수를 받는 콜백. 이 함수를 부른 스레드에서 호출된다.
    """
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-nostats", "-progress", "pipe:1", *args]
    printable = " ".join(cmd)
    state = {"last": time.monotonic(), "stalled": False, "cancelled": False}

    with tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
            )
        except OSError as e:
            return RunResult(False, -1, f"FFmpeg를 실행할 수 없습니다: {e}", command=printable)

        done = threading.Event()

        def watchdog() -> None:
            while not done.wait(0.25):
                if cancel is not None and cancel.is_set():
                    state["cancelled"] = True
                elif time.monotonic() - state["last"] > stall_timeout:
                    state["stalled"] = True
                else:
                    continue
                _kill(proc)
                return

        watcher = threading.Thread(target=watchdog, daemon=True)
        watcher.start()
        try:
            assert proc.stdout is not None
            seen: dict[bytes, bytes] = {}
            for raw in proc.stdout:
                # FFmpeg는 멈춰 있어도 진행 상황을 계속 출력한다. 값이 실제로 바뀔 때만 진행으로 본다.
                key, _, value = raw.partition(b"=")
                if key in (b"frame", b"out_time_us", b"total_size") and seen.get(key) != value:
                    seen[key] = value
                    state["last"] = time.monotonic()
                if on_frame is not None and raw.startswith(b"frame="):
                    try:
                        on_frame(int(raw[6:].strip()))
                    except ValueError:
                        pass
            proc.wait()
        except BaseException:
            _kill(proc)
            raise
        finally:
            done.set()
            watcher.join(timeout=15)
            _kill(proc)
            if proc.stdout is not None:
                proc.stdout.close()

        err.seek(0)
        text = err.read().decode("utf-8", "replace")[-STDERR_TAIL:]

    ok = proc.returncode == 0 and not state["stalled"] and not state["cancelled"]
    return RunResult(ok, proc.returncode if proc.returncode is not None else -1, text,
                     state["stalled"], state["cancelled"], printable)


def run_simple(args: list[str], *, timeout: float = 120.0) -> tuple[int, bytes, str]:
    """짧게 끝나는 명령(ffprobe 등)을 실행한다. (종료 코드, stdout, stderr)"""
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return -1, b"", "시간 초과"
    except OSError as e:
        return -1, b"", str(e)
    return r.returncode, r.stdout, r.stderr.decode("utf-8", "replace")
