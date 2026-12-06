"""AIVID 간편 실행기

더블클릭 파일(AIVID.command, AIVID.bat) 또는 `python3 launcher.py`로 실행함.
  1. .venv가 없으면 만들고, requirements.txt가 바뀌었으면 패키지를 설치함
  2. 자막을 넣을 수 있는 FFmpeg를 찾고, 없으면 설치를 시도함(맥: brew, 윈도우: winget).
     brew나 winget이 없으면 설치 방법을 화면에 안내함
  3. 비어 있는 포트를 찾아 Streamlit 서버를 띄움
  4. 주소창 없는 앱 창으로 화면을 열음(Chrome, Edge가 없으면 기본 브라우저)
이 창에서 Ctrl+C를 누르거나 창을 닫으면 서버가 종료됨.

옵션:
  --no-window          앱 창을 열지 않음
  --port 8501          시작 포트 지정
  --use-current-python .venv 대신 지금 쓰는 파이썬으로 실행함(설치도 건너뜀)
"""
import argparse
import hashlib
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
STAMP = VENV / ".requirements.sha256"
APP = ROOT / "ui.py"
LOG = Path.home() / "AIVID_projects" / "server.log"
EXE = ".exe" if os.name == "nt" else ""


def say(message):
    print(f"[AIVID] {message}", flush=True)


def venv_python():
    sub = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    return VENV / sub


# faster-whisper가 쓰는 onnxruntime이 아직 파이썬 3.15 이상용 설치 파일을 내지 않아서 범위를 제한함
PY_MIN = (3, 11)
PY_MAX = (3, 14)


def version_ok(version):
    return PY_MIN <= tuple(version[:2]) <= PY_MAX


def python_version(python):
    """실행 파일의 파이썬 버전을 (주, 부)로 돌려줌. 알 수 없으면 None"""
    out = _run([str(python), "-c", "import sys; print('%d.%d' % sys.version_info[:2])"]).strip()
    try:
        major, minor = out.splitlines()[-1].split(".")
        return int(major), int(minor)
    except (ValueError, IndexError):
        return None


def find_supported_python():
    """3.11 ~ 3.14 파이썬 경로를 찾음. 지금 쓰는 파이썬이 맞으면 그것을 씀. 없으면 None"""
    if version_ok(sys.version_info):
        return Path(sys.executable)
    for minor in range(PY_MAX[1], PY_MIN[1] - 1, -1):
        names = [f"python3.{minor}"]
        found = [shutil.which(n) for n in names]
        found += [f"/opt/homebrew/bin/python3.{minor}", f"/usr/local/bin/python3.{minor}"]
        if os.name == "nt":
            local = os.environ.get("LOCALAPPDATA", "")
            if local:
                found.append(str(Path(local) / "Programs" / "Python" / f"Python3{minor}" / "python.exe"))
        for c in found:
            if c and Path(c).is_file() and python_version(c) == (3, minor):
                return Path(c)
        if os.name == "nt" and shutil.which("py"):
            exe = _run(["py", f"-3.{minor}", "-c", "import sys; print(sys.executable)"]).strip().splitlines()
            if exe and Path(exe[-1]).is_file() and python_version(exe[-1]) == (3, minor):
                return Path(exe[-1])
    return None


PY_INSTALL = "3.13"  # 자동 설치할 버전


def try_install_python():
    """3.11 ~ 3.14 파이썬 설치를 시도함. 되면 경로를, 안 되면 None을 돌려줌"""
    say(f"파이썬 {PY_MIN[0]}.{PY_MIN[1]} ~ {PY_MAX[0]}.{PY_MAX[1]} 버전을 찾지 못했습니다. (현재 {sys.version.split()[0]})")
    say("음성 인식(faster-whisper)이 쓰는 onnxruntime이 아직 더 새로운 파이썬을 지원하지 않아서 맞는 버전을 설치합니다.")
    if sys.platform == "darwin":
        brew = find_brew()
        if brew is None:
            say("Homebrew가 없어서 파이썬을 자동으로 설치할 수 없습니다.")
            say("1) 터미널에 아래 명령어를 붙여넣어 Homebrew를 설치하세요. (관리자 암호가 필요합니다.)")
            say(f"   {HOMEBREW_INSTALL}")
            say("2) 설치가 끝나면 이 실행 파일(AIVID.command)을 다시 실행하세요.")
            return None
        say(f"파이썬을 Homebrew로 설치합니다: brew install python@{PY_INSTALL}")
        say("처음에는 몇 분 걸릴 수 있습니다. 취소하려면 Ctrl+C를 누르세요.")
        if subprocess.run([brew, "install", f"python@{PY_INSTALL}"]).returncode != 0:
            say(f"brew로 설치하지 못했습니다. 터미널에서 직접 실행해 오류를 확인해 주세요: brew install python@{PY_INSTALL}")
            return None
    elif os.name == "nt":
        winget = shutil.which("winget")
        if winget is None:
            say("winget을 찾지 못해서 파이썬을 자동으로 설치할 수 없습니다.")
            say("1) Microsoft Store에서 '앱 설치 관리자(App Installer)'를 설치하거나 업데이트해 winget을 쓸 수 있게 하세요.")
            say("2) 명령 프롬프트에서 아래 명령어를 실행하세요.")
            say(f"   winget install --id Python.Python.{PY_INSTALL} -e")
            say("3) 설치가 끝나면 이 실행 파일(AIVID.bat)을 다시 실행하세요.")
            return None
        say(f"파이썬을 winget으로 설치합니다: winget install Python.Python.{PY_INSTALL}")
        say("처음에는 몇 분 걸릴 수 있습니다. 취소하려면 Ctrl+C를 누르세요.")
        cmd = [winget, "install", "--id", f"Python.Python.{PY_INSTALL}", "-e",
               "--accept-source-agreements", "--accept-package-agreements"]
        if subprocess.run(cmd).returncode != 0:
            say("winget으로 설치하지 못했습니다. 명령 프롬프트에서 직접 실행해 오류를 확인해 보세요:")
            say(f"   winget install --id Python.Python.{PY_INSTALL} -e")
            return None
    else:
        say(f"패키지 관리자로 파이썬 {PY_INSTALL}을 설치해 주세요. (예: sudo apt install python{PY_INSTALL})")
        return None

    found = find_supported_python()
    if found is None:
        say("설치는 끝났지만 파이썬을 아직 찾지 못했습니다. 이 창을 닫고 실행 파일을 다시 실행해 보세요.")
    return found


def ensure_env():
    """가상환경과 패키지를 준비함. 준비된 파이썬 경로를 돌려줌"""
    python = venv_python()
    if python.exists():
        version = python_version(python)
        if version is None or not version_ok(version):
            say("가상환경의 파이썬 버전이 맞지 않아 다시 만듭니다.")
            shutil.rmtree(VENV, ignore_errors=True)

    if not python.exists():
        base = find_supported_python() or try_install_python()
        if base is None:
            sys.exit(1)
        say(f"처음 실행이라 가상환경을 만드는 중입니다. (.venv, 파이썬 {python_version(base)[0]}.{python_version(base)[1]})")
        if subprocess.run([str(base), "-m", "venv", str(VENV)]).returncode != 0:
            say("가상환경을 만들지 못했습니다. 위 오류를 확인해 주세요.")
            sys.exit(1)

    req = ROOT / "requirements.txt"
    digest = hashlib.sha256(req.read_bytes()).hexdigest()
    done = STAMP.read_text().strip() if STAMP.exists() else ""
    if digest != done:
        say("필요한 패키지를 설치하는 중입니다. 처음에는 몇 분 걸릴 수 있습니다.")
        result = subprocess.run([str(python), "-m", "pip", "install", "-r", str(req)])
        if result.returncode != 0:
            say("패키지 설치에 실패했습니다. 인터넷 연결을 확인한 뒤 다시 실행해 주세요.")
            sys.exit(1)
        STAMP.write_text(digest)
    return python


def _run(args):
    try:
        r = subprocess.run(args, capture_output=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (r.stdout + r.stderr).decode("utf-8", "replace")


def ffmpeg_usable(path):
    """영상 만들기에 쓸 수 있는 FFmpeg인지 확인합니다: 실행 가능, libx264, 자막 필터(libass), ffprobe"""
    path = Path(path)
    if not path.is_file():
        return False
    if "ffmpeg version" not in _run([str(path), "-hide_banner", "-version"]):
        return False
    if " libx264 " not in _run([str(path), "-hide_banner", "-encoders"]):
        return False
    filters = _run([str(path), "-hide_banner", "-filters"])
    if not any(line.split()[1:2] == ["subtitles"] for line in filters.splitlines() if line.strip()):
        return False
    probe = path.with_name(f"ffprobe{EXE}")
    probe_path = probe if probe.is_file() else (shutil.which("ffprobe") or "")
    return bool(probe_path) and "ffprobe version" in _run([str(probe_path), "-hide_banner", "-version"])


def ffmpeg_candidates():
    """FFmpeg가 있을 만한 위치. AIVID_FFMPEG -> ffmpeg-full(brew) -> winget -> PATH"""
    found = []
    explicit = os.environ.get("AIVID_FFMPEG", "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        found.append(p / f"ffmpeg{EXE}" if p.is_dir() else p)
    for d in ("/opt/homebrew/opt/ffmpeg-full/bin", "/usr/local/opt/ffmpeg-full/bin"):
        found.append(Path(d) / "ffmpeg")
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            winget = Path(local) / "Microsoft" / "WinGet"
            found.append(winget / "Links" / "ffmpeg.exe")
            found.extend(sorted((winget / "Packages").glob("Gyan.FFmpeg*/**/bin/ffmpeg.exe")))
    on_path = shutil.which("ffmpeg")
    if on_path:
        found.append(Path(on_path))
    return found


def find_ffmpeg():
    for c in ffmpeg_candidates():
        if ffmpeg_usable(c):
            return c
    return None


HOMEBREW_INSTALL = '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'


def find_brew():
    path = shutil.which("brew")
    if path:
        return path
    for c in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
        if Path(c).is_file():
            return c
    return None


def try_install_ffmpeg():
    """패키지 관리자로 FFmpeg 설치를 시도함. 되면 True. 안 되면 직접 설치하는 방법을 안내함"""
    if sys.platform == "darwin": # 다윈 커널은 맥 OS
        brew = find_brew()
        if brew is None:
            say("Homebrew가 없어서 FFmpeg를 자동으로 설치할 수 없습니다.")
            say("1) 터미널에 아래 명령어를 붙여넣어 Homebrew를 설치하세요. (관리자 암호가 필요합니다.)")
            say(f"   {HOMEBREW_INSTALL}")
            say("2) 설치가 끝나면 이 실행 파일(AIVID.command)을 다시 실행하세요.")
            return False
        say("FFmpeg(자막 기능 포함)를 Homebrew로 설치합니다: brew install ffmpeg-full")
        say("처음에는 몇 분 걸릴 수 있습니다. 취소하려면 Ctrl+C를 누르세요.")
        if subprocess.run([brew, "install", "ffmpeg-full"]).returncode == 0:
            return True
        say("brew로 설치하지 못했습니다. 터미널에서 직접 실행해 오류를 확인해 주세요: brew install ffmpeg-full")
        return False

    if os.name == "nt": # NT 커널은 윈도우
        winget = shutil.which("winget")
        if winget is None:
            say("winget을 찾지 못해서 FFmpeg를 자동으로 설치할 수 없습니다.")
            say("1) Microsoft Store에서 '앱 설치 관리자(App Installer)'를 설치하거나 업데이트해 winget을 쓸 수 있게 하세요.")
            say("2) 명령 프롬프트에서 아래 명령어를 실행하세요.")
            say("   winget install --id Gyan.FFmpeg -e")
            say("3) 설치가 끝나면 이 실행 파일(AIVID.bat)을 다시 실행하세요.")
            return False
        say("FFmpeg(자막 기능 포함)를 winget으로 설치합니다: winget install Gyan.FFmpeg")
        say("처음에는 몇 분 걸릴 수 있습니다. 취소하려면 Ctrl+C를 누르세요.")
        cmd = [winget, "install", "--id", "Gyan.FFmpeg", "-e",
               "--accept-source-agreements", "--accept-package-agreements"]
        if subprocess.run(cmd).returncode == 0:
            return True
        say("winget으로 설치하지 못했습니다. 명령 프롬프트에서 직접 실행해 오류를 확인해 보세요:")
        say("   winget install --id Gyan.FFmpeg -e")
        return False

    say("FFmpeg를 자동으로 설치하지 않는 환경입니다. 패키지 관리자로 설치해 주세요. (예: sudo apt install ffmpeg)") # 리눅스 등 상정하지 못한 환경
    return False


def prepare_ffmpeg():
    """쓸 수 있는 FFmpeg 경로를 돌려줌. 없으면 설치를 시도하고, 끝내 없으면 None"""
    found = find_ffmpeg()
    if found:
        return found
    if try_install_ffmpeg():
        found = find_ffmpeg()
        if found:
            return found
        say("설치는 끝났지만 FFmpeg를 아직 찾지 못했습니다. 이 창을 닫고 실행 파일을 다시 실행해 보세요.")
    return None


def find_port(start):
    for port in range(start, start + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    say("비어 있는 포트를 찾지 못했습니다.")
    sys.exit(1)


def wait_ready(proc, port, timeout=90):
    url = f"http://127.0.0.1:{port}/_stcore/health"
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


def app_window_command(url):
    """주소창 없는 앱 창으로 여는 명령. 못 찾으면 None"""
    if sys.platform == "darwin": # 맥
        for name in ("Google Chrome", "Microsoft Edge"):
            if Path(f"/Applications/{name}.app").exists():
                return ["open", "-na", name, "--args", f"--app={url}"]
            
    elif os.name == "nt": # 윈도우
        roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        parts = ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")
        for part in parts:
            for root in roots:
                if root and (Path(root) / part).exists():
                    return [str(Path(root) / part), f"--app={url}"]
                
    else: # 상정하지 못한 시스템
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            path = shutil.which(name)
            if path:
                return [path, f"--app={url}"]
    return None


def open_window(url):
    command = app_window_command(url)
    try:
        if command:
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    except OSError:
        pass
    webbrowser.open(url)


def main():
    parser = argparse.ArgumentParser(description="AIVID 실행기")
    parser.add_argument("--no-window", action="store_true")
    parser.add_argument("--port", type=int, default=8501)
    parser.add_argument("--use-current-python", action="store_true")
    args = parser.parse_args()

    # 종료 신호(SIGTERM)도 Ctrl+C와 같게 처리해서 서버가 남지 않게 함
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))

    if args.use_current_python:
        python = Path(sys.executable)
    else:
        python = ensure_env()
    env = os.environ.copy()
    ffmpeg = prepare_ffmpeg()
    if ffmpeg:
        env["AIVID_FFMPEG"] = str(ffmpeg)  # video_editor가 이 FFmpeg를 가장 먼저 씀
        say(f"FFmpeg: {ffmpeg}")
    else:
        say("자막을 넣을 수 있는 FFmpeg를 준비하지 못했습니다. 화면은 열리지만 영상 만들기는 실패합니다.")
        say("  설치한 FFmpeg가 있으면 환경변수 AIVID_FFMPEG에 경로를 지정하고 다시 실행하세요.")

    port = find_port(args.port)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    say("서버를 시작하는 중입니다.")
    with open(LOG, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [
                str(python), "-m", "streamlit", "run", str(APP),
                "--server.port", str(port),
                "--server.headless", "true",
                "--browser.gatherUsageStats", "false",
            ],
            cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            if not wait_ready(proc, port):
                say(f"서버를 시작하지 못했습니다. 로그: {LOG}")
                proc.terminate()
                sys.exit(1)
            url = f"http://localhost:{port}"
            say(f"실행 중: {url}")
            say("종료하려면 이 창에서 Ctrl+C를 누르거나 창을 닫으세요.")
            if not args.no_window:
                open_window(url)
            proc.wait()
        except KeyboardInterrupt:
            say("종료하는 중입니다.")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()


if __name__ == "__main__":
    main()
