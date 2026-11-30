"""FFmpeg 실행기 테스트: 멈춘 프로세스와 중단 신호 처리."""
import os
import threading
import time
import unittest

from tests import media
from video_editor.ffmpeg import run_ffmpeg

# 실시간 속도로 60초 동안 도는 명령. 진행 상황 출력 주기를 길게 잡아 "응답 없음"을 흉내 낸다.
SLOW = ["-stats_period", "1000", "-re", "-f", "lavfi", "-i", "testsrc=d=60:r=10", "-f", "null", "-"]


@unittest.skipUnless(media.ENV.ok, "FFmpeg가 없어 건너뜀")
class RunnerTest(unittest.TestCase):
    def test_success_reports_frames(self):
        frames = []
        r = run_ffmpeg(media.ENV.ffmpeg, ["-f", "lavfi", "-i", "testsrc=d=1:r=10", "-f", "null", "-"],
                       on_frame=frames.append)
        self.assertTrue(r.ok, r.stderr)
        self.assertEqual(frames[-1], 10)

    def test_failure_returns_stderr(self):
        r = run_ffmpeg(media.ENV.ffmpeg, ["-i", "없는 파일.mp4", "-f", "null", "-"])
        self.assertFalse(r.ok)
        self.assertIn("없는 파일.mp4", r.stderr)
        self.assertFalse(r.stalled or r.cancelled)

    def test_missing_executable(self):
        r = run_ffmpeg("/없는/경로/ffmpeg", ["-version"])
        self.assertFalse(r.ok)
        self.assertEqual(r.returncode, -1)

    def test_stalled_process_is_killed(self):
        started = time.monotonic()
        r = run_ffmpeg(media.ENV.ffmpeg, SLOW, stall_timeout=1.0)
        self.assertFalse(r.ok)
        self.assertTrue(r.stalled)
        self.assertLess(time.monotonic() - started, 10)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO가 없는 운영체제")
    def test_input_that_stops_delivering_data_counts_as_stalled(self):
        """FFmpeg는 입력이 멈춰도 진행 상황을 계속 출력한다. 값이 바뀌지 않으면 멈춘 것으로 본다."""
        fifo = str(media.workdir() / "stuck.fifo")
        os.mkfifo(fifo)
        release = threading.Event()

        def writer():
            with open(fifo, "wb") as f:
                f.write(bytes(16 * 16) * 10)   # 1초 분량만 주고 멈춘다
                f.flush()
                release.wait(30)

        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        started = time.monotonic()
        try:
            r = run_ffmpeg(media.ENV.ffmpeg, ["-f", "rawvideo", "-pix_fmt", "gray", "-s", "16x16", "-r", "10",
                                              "-i", fifo, "-f", "null", "-"], stall_timeout=2.0)
        finally:
            release.set()
            thread.join(timeout=5)
        self.assertTrue(r.stalled, r.stderr)
        self.assertLess(time.monotonic() - started, 15)

    def test_cancel_kills_the_process(self):
        cancel = threading.Event()
        threading.Timer(0.5, cancel.set).start()
        started = time.monotonic()
        r = run_ffmpeg(media.ENV.ffmpeg, SLOW, cancel=cancel)
        self.assertFalse(r.ok)
        self.assertTrue(r.cancelled)
        self.assertLess(time.monotonic() - started, 10)


if __name__ == "__main__":
    unittest.main()
