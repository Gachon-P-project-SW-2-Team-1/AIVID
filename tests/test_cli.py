"""명령행 도구 테스트."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from tests import media

ROOT = str(Path(__file__).resolve().parent.parent)


def cli(*args):
    r = subprocess.run([sys.executable, "-m", "video_editor", *args], cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr


@unittest.skipUnless(media.ENV.ok, "FFmpeg가 없어 건너뜀")
class CliTest(unittest.TestCase):
    def test_check(self):
        code, out, _ = cli("check")
        self.assertEqual(code, 0)
        self.assertIn("컷 편집: 가능", out)
        code, out, _ = cli("check", "--json")
        self.assertTrue(json.loads(out)["ok"])

    def test_probe(self):
        code, out, _ = cli("probe", media.make_video())
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual((data["width"], data["fps"], data["total_frames"]), (media.WIDTH, "30/1", 360))
        code, _, err = cli("probe", "없는 영상.mp4")
        self.assertEqual(code, 1)
        self.assertIn("찾을 수 없습니다", err)

    def test_audio(self):
        wav = str(media.workdir() / "cli.wav")
        code, out, _ = cli("audio", media.make_video(), "-o", wav)
        self.assertEqual(code, 0)
        self.assertIn("16000Hz", out)
        self.assertTrue(Path(wav).is_file())

    def test_render_with_plan_files(self):
        work = media.workdir()
        transcript = [{"id": 1, "start": 1.0, "end": 2.5, "text": "하나"}, {"id": 2, "start": 3.0, "end": 4.5, "text": "둘"},
                      {"id": 3, "start": 6.0, "end": 8.0, "text": "셋"}]
        plan = {"version": "1.0", "keep": [{"from_seg": 3, "to_seg": 3, "start": 6.0, "end": 8.0},
                                           {"from_seg": 1, "to_seg": 1, "start": 1.0, "end": 2.5}],
                "auto_subtitles": False, "styles": {}, "subtitles": []}
        (work / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        (work / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False), encoding="utf-8")
        out_path = str(work / "cli 결과.mp4")
        code, out, err = cli("render", "--video", media.make_video(), "--plan", str(work / "plan.json"),
                             "--transcript", str(work / "transcript.json"), "-o", out_path, "--no-pad", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["frames"], 105)
        self.assertEqual([(r["start"], r["end"]) for r in data["planned_ranges"]], [(6.0, 8.0), (1.0, 2.5)])
        self.assertEqual(media.frame_numbers(out_path), list(range(180, 240)) + list(range(30, 75)))

    def test_render_with_keep_ranges(self):
        """UI 예시 카드의 요청: "3초부터 15초까지 구간만 잘라서 추출해 줘" 형태."""
        out_path = str(media.workdir() / "cli_keep.mp4")
        code, out, err = cli("render", "--video", media.make_video(), "--keep", "3-5.5", "-o", out_path)
        self.assertEqual(code, 0, err)
        self.assertIn("2.50초", out)
        self.assertEqual(media.frame_numbers(out_path), list(range(90, 165)))

    def test_render_failure_exit_code(self):
        code, _, err = cli("render", "--video", media.make_video(), "--keep", "50-60", "-o",
                           str(media.workdir() / "cli_fail.mp4"))
        self.assertEqual(code, 1)
        self.assertIn("[plan]", err)
        code, _, err = cli("render", "--video", media.make_video(), "-o", "x.mp4")
        self.assertNotEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
