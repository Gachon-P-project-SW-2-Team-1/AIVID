"""실제로 렌더링하는 통합 테스트. FFmpeg가 없으면 건너뛴다."""
import dataclasses
import math
import os
import shutil
import threading
import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

from tests import media
from video_editor import RenderOptions, build_timeline, probe, render

NO_PAD = dict(pad_before=0.0, pad_after=0.0)
SYNC_TOLERANCE = 0.003   # 초. 비프 시작 위치 허용 오차
AAC_FRAME = 1024         # AAC는 1024샘플 단위라 끝에서 이만큼까지 길이가 달라질 수 있다

# 12초 영상용 대본: 발화 사이에 0.5초 틈
TRANSCRIPT = [
    {"id": 1, "start": 0.6, "end": 2.1, "text": "하나"},
    {"id": 2, "start": 2.6, "end": 4.1, "text": "둘"},
    {"id": 3, "start": 4.6, "end": 6.1, "text": "셋"},
    {"id": 4, "start": 6.6, "end": 8.1, "text": "넷"},
    {"id": 5, "start": 8.6, "end": 10.1, "text": "다섯"},
    {"id": 6, "start": 10.6, "end": 11.6, "text": "여섯"},
]


def seg(a, b):
    by_id = {s["id"]: s for s in TRANSCRIPT}
    return {"from_seg": a, "to_seg": b, "start": by_id[a]["start"], "end": by_id[b]["end"]}


def source_frames(outcome, fps):
    """applied_ranges대로라면 결과에 들어 있어야 하는 원본 프레임 번호."""
    return [n for r in outcome.applied_ranges
            for n in range(round(r["start"] * fps), round(r["end"] * fps))]


@unittest.skipUnless(media.ENV.ok, "FFmpeg가 없어 건너뜀")
class RenderCase(unittest.TestCase):
    def setUp(self):
        self.out_dir = media.workdir() / f"out_{self.id().split('.')[-1]}"
        shutil.rmtree(self.out_dir, ignore_errors=True)
        self.out_dir.mkdir()
        self.out = str(self.out_dir / "result.mp4")

    def render(self, plan, source, **kw):
        options = kw.pop("options", None) or RenderOptions(**kw.pop("opts", {}))
        return render(plan, source, output=self.out, options=options, **kw)

    def assert_ok(self, outcome):
        self.assertTrue(outcome.ok, f"[{outcome.error_kind}] {outcome.user_message}")
        self.assertTrue(os.path.isfile(outcome.output_path))


class CutAccuracyTest(RenderCase):
    """프레임 수, 컷 정확도, 오디오 샘플 수, 싱크를 프레임레이트별로 검사한다."""

    def check(self, fps_text):
        fps = Fraction(fps_text)
        src = media.make_video(f"src_{fps.numerator}_{fps.denominator}.mp4", fps=fps_text)
        # 순서를 뒤바꾼 계획: 4~5번(병합됨), 2번, 6번
        plan = {"version": "1.0", "keep": [seg(4, 4), seg(5, 5), seg(2, 2), seg(6, 6)]}
        out = self.render(plan, src, transcript=TRANSCRIPT)
        self.assert_ok(out)
        self.assertEqual(out.chunk_count, 3)

        # 컷 정확도: 모든 프레임이 원본의 정확한 프레임이다
        expected = source_frames(out, fps)
        self.assertEqual(media.frame_numbers(out.output_path), expected)
        self.assertEqual(out.frames, len(expected))

        info = media.stream_info(out.output_path)
        self.assertEqual(int(info["video"]["nb_read_frames"]), len(expected))

        # 오디오 길이와 싱크
        samples = media.audio_samples(out.output_path)
        want = round(out.frames * 48000 / fps)
        self.assertLessEqual(abs(len(samples) - want), AAC_FRAME)
        timeline = build_timeline(plan, probe(src).duration, fps, TRANSCRIPT)
        self.assertEqual([(c.start, c.end) for c in timeline.chunks],
                         [(r["start"], r["end"]) for r in out.applied_ranges])
        onsets = media.beep_onsets(samples)
        want_onsets = media.expected_onsets(timeline.chunks)
        self.assertGreaterEqual(len(want_onsets), 5)
        for t in want_onsets:
            nearest = min(onsets, key=lambda o: abs(o - t))
            self.assertLess(abs(nearest - t), SYNC_TOLERANCE, f"{t:.4f}초의 비프가 {nearest:.4f}초에 있음")
        self.assertTrue(media.decodes_cleanly(out.output_path))
        return out, info

    def test_30fps(self):
        out, info = self.check("30")
        # 출력 규격
        v, a = info["video"], info["audio"]
        self.assertEqual((v["codec_name"], v["pix_fmt"]), ("h264", "yuv420p"))
        self.assertEqual((int(v["width"]), int(v["height"])), (media.WIDTH, media.HEIGHT))
        self.assertEqual((a["codec_name"], a["sample_rate"], int(a["channels"])), ("aac", "48000", 2))
        self.assertEqual(Fraction(v["avg_frame_rate"]), 30)
        self.assertTrue(media.moov_before_mdat(out.output_path))
        self.assertAlmostEqual(float(info["format"]["duration"]), out.duration, delta=0.05)

    def test_29_97fps(self):
        out, info = self.check("30000/1001")
        self.assertAlmostEqual(float(Fraction(info["video"]["avg_frame_rate"])), 29.97, places=2)

    def test_59_94fps(self):
        self.check("60000/1001")

    def test_planned_ranges_ignore_padding_and_merging(self):
        src = media.make_video()
        plan = {"keep": [seg(4, 4), seg(5, 5), seg(2, 2)]}
        out = self.render(plan, src, transcript=TRANSCRIPT)
        self.assert_ok(out)
        self.assertEqual([(r["start"], r["end"]) for r in out.planned_ranges],
                         [(6.6, 8.1), (8.6, 10.1), (2.6, 4.1)])
        self.assertEqual(len(out.applied_ranges), 2)
        first = out.applied_ranges[0]
        self.assertAlmostEqual(first["start"], 6.55, delta=1 / 60 + 1e-9)   # 앞 여유 0.05초
        self.assertAlmostEqual(first["end"], 10.25, delta=1 / 60 + 1e-9)    # 뒤 여유 0.15초
        self.assertEqual((first["out_start"], first["from_seg"], first["to_seg"]), (0.0, 4, 5))

    def test_cut_points_that_are_not_on_frames(self):
        src = media.make_video()
        out = self.render({"keep": [{"start": 3.014, "end": 5.021}, {"start": 0.249, "end": 0.951}]}, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertEqual(media.frame_numbers(out.output_path), list(range(90, 151)) + list(range(7, 29)))

    def test_single_frame_and_first_and_last_frames(self):
        src = media.make_video()
        plan = {"keep": [{"start": 11.9, "end": 12.0}, {"start": 5.0, "end": 5.01}, {"start": 0.0, "end": 0.1}]}
        out = self.render(plan, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertEqual(media.frame_numbers(out.output_path), [357, 358, 359, 150, 0, 1, 2])
        self.assertTrue(media.decodes_cleanly(out.output_path))

    def test_hundred_cuts(self):
        src = media.make_video()
        # 3프레임짜리 구간 100개를 뒤섞은 순서로
        order = [(i * 37) % 100 for i in range(100)]
        plan = {"keep": [{"start": k * 0.11, "end": k * 0.11 + 0.1} for k in order]}
        out = self.render(plan, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertEqual(out.chunk_count, 100)
        self.assertEqual(media.frame_numbers(out.output_path), source_frames(out, 30))
        self.assertLessEqual(abs(len(media.audio_samples(out.output_path)) - out.frames * 1600), AAC_FRAME)
        self.assertTrue(media.decodes_cleanly(out.output_path))


class WholeVideoTest(RenderCase):
    def test_subtitle_only_request_keeps_the_whole_video(self):
        """"자막만 달아줘": 모든 구간을 유지하는 계획은 영상 앞뒤와 발화 사이를 자르지 않는다."""
        src = media.make_video()
        out = self.render({"keep": [seg(1, 3), seg(4, 6)]}, src, transcript=TRANSCRIPT)
        self.assert_ok(out)
        self.assertEqual(media.frame_numbers(out.output_path), list(range(360)))
        self.assertTrue(any("영상 전체" in n for n in out.notices))
        self.assertEqual(out.chunk_count, 1)

    def test_same_plan_without_the_rule(self):
        src = media.make_video()
        out = self.render({"keep": [seg(1, 6)]}, src, transcript=TRANSCRIPT,
                          opts=dict(keep_all_renders_whole=False, **NO_PAD))
        self.assert_ok(out)
        self.assertEqual(media.frame_numbers(out.output_path), list(range(18, 348)))


class ProgressAndCleanupTest(RenderCase):
    def test_progress_is_monotonic_and_on_the_calling_thread(self):
        src = media.make_video()
        seen = []
        out = self.render({"keep": [seg(5, 5), seg(1, 2)]}, src, transcript=TRANSCRIPT,
                          on_progress=lambda p: seen.append((p.ratio, p.stage, threading.get_ident())))
        self.assert_ok(out)
        ratios = [r for r, _, _ in seen]
        self.assertEqual(ratios, sorted(ratios))
        self.assertEqual((ratios[0], ratios[-1]), (0.0, 1.0))
        self.assertEqual({t for _, _, t in seen}, {threading.get_ident()})
        self.assertEqual([s for _, s, _ in seen if s in ("analyze", "done")], ["analyze", "done"])
        self.assertIn("encode", {s for _, s, _ in seen})

    def test_broken_callback_does_not_break_rendering(self):
        def boom(_):
            raise RuntimeError("화면 갱신 실패")
        self.assert_ok(self.render({"keep": [seg(2, 2)]}, media.make_video(), on_progress=boom))

    def test_one_failure_stops_the_remaining_chunks(self):
        import sys
        render_module = sys.modules["video_editor.render"]
        calls = []
        real = render_module.run_ffmpeg

        def flaky(ffmpeg, args, **kw):
            calls.append(args)
            if len(calls) == 1:
                return render_module.RunResult(False, 1, "구간 실패")
            return real(ffmpeg, args, **kw)

        plan = {"keep": [{"start": k * 0.2, "end": k * 0.2 + 0.1} for k in range(40)]}
        with mock.patch.object(render_module, "run_ffmpeg", flaky):
            out = self.render(plan, media.make_video(), opts=dict(workers=1, **NO_PAD))
        self.assertEqual((out.ok, out.error_kind), (False, "ffmpeg"))
        self.assertLessEqual(len(calls), 2)   # 남은 39개 구간은 시작하지 않는다
        self.assertEqual(os.listdir(self.out_dir), ["result.render.log"])

    def test_only_the_result_is_left_behind(self):
        self.assert_ok(self.render({"keep": [seg(2, 2), seg(1, 1)]}, media.make_video()))
        self.assertEqual(os.listdir(self.out_dir), ["result.mp4"])

    def test_failure_leaves_nothing_but_a_log(self):
        out = self.render({"keep": [seg(2, 2)]}, media.make_video(), opts=dict(preset="없는프리셋"))
        self.assertFalse(out.ok)
        self.assertEqual(out.error_kind, "ffmpeg")
        self.assertEqual(os.listdir(self.out_dir), ["result.render.log"])
        self.assertEqual(out.log_path, str((self.out_dir / "result.render.log").resolve()))
        self.assertIn("libx264", Path(out.log_path).read_text(encoding="utf-8"))

    def test_existing_output_survives_a_failed_render(self):
        Path(self.out).write_bytes(b"old result")
        out = self.render({"keep": [seg(2, 2)]}, media.make_video(), opts=dict(preset="없는프리셋"))
        self.assertFalse(out.ok)
        self.assertEqual(Path(self.out).read_bytes(), b"old result")


@unittest.skipUnless(media.ENV.ok and media.ENV.has_subtitles, "자막 필터가 있는 FFmpeg가 없어 건너뜀")
class SubtitleBurnTest(RenderCase):
    LINES = [
        (6.9, 7.9, "여기서 " + media.HIGHLIGHT + "을 누릅니다"),   # 4번 구간 안. 강조 단어는 노란색
        (2.8, 3.6, "흰색 자막"),                                  # 2번 구간 안
        (0.8, 1.6, "잘려 나갈 " + media.HIGHLIGHT),               # 1번 구간(버림)
    ]

    def shown(self, path):
        counts = media.text_pixels(path)
        yellow = [i for i, (y, _) in enumerate(counts) if y > 30]
        white_only = [i for i, (y, w) in enumerate(counts) if w > 30 and y <= 30]
        return yellow, white_only

    def check(self, fps_text):
        fps = Fraction(fps_text)
        src = media.make_video(f"src_{fps.numerator}_{fps.denominator}.mp4", fps=fps_text)
        ass = media.make_ass("burn.ass", self.LINES)
        plan = {"keep": [seg(4, 4), seg(2, 2)]}   # 순서를 뒤바꾼다
        out = self.render(plan, src, transcript=TRANSCRIPT, subtitles=ass)
        self.assert_ok(out)
        self.assertTrue(out.subtitles_burned)
        timeline = build_timeline(plan, probe(src).duration, fps, TRANSCRIPT)

        def frames(start, end):
            # libass는 시작 시각 이상, 끝 시각 미만인 프레임에 자막을 그린다
            (a, b), = timeline.map_span(start, end)
            a, b = Fraction(a).limit_denominator(100000), Fraction(b).limit_denominator(100000)
            return list(range(math.ceil(a * fps), math.ceil(b * fps)))

        yellow, white_only = self.shown(out.output_path)
        self.assertEqual(yellow, frames(6.9, 7.9))       # 강조 자막: 정확히 이 프레임들에만
        self.assertEqual(white_only, frames(2.8, 3.6))   # 흰색 자막
        # 컷 자체도 여전히 정확하다 (막대는 화면 위쪽이라 자막과 겹치지 않는다)
        self.assertEqual(media.frame_numbers(out.output_path), source_frames(out, fps))
        return out, timeline

    def test_30fps_and_exported_files(self):
        out, timeline = self.check("30")
        self.assertEqual(sorted(os.listdir(self.out_dir)), ["result.ass", "result.mp4", "result.srt"])
        a = timeline.to_output(6.9)
        b = timeline.to_output(2.8)
        srt = Path(out.subtitle_paths["srt"]).read_text(encoding="utf-8")
        self.assertIn("여기서 전원 버튼을 누릅니다", srt)
        self.assertIn("흰색 자막", srt)
        self.assertNotIn("잘려 나갈", srt)
        self.assertLess(srt.index("여기서"), srt.index("흰색"))
        from video_editor import subtitles as subs
        exported = subs.load_ass(out.subtitle_paths["ass"])
        self.assertEqual(len(exported.dialogues), 2)
        self.assertAlmostEqual(exported.dialogues[0].start, a, delta=0.006)
        self.assertAlmostEqual(exported.dialogues[1].start, b, delta=0.006)
        self.assertIn("\\c&H00E6FF&", exported.dialogues[0].text)   # 스타일은 그대로

        # 내보낸 자막을 자막 없는 결과 영상에 다시 입혀도 같은 프레임에 나온다 = 번인과 파일이 일치한다
        burned = self.shown(out.output_path)
        plain = render({"keep": [seg(4, 4), seg(2, 2)]}, media.make_video("src_30_1.mp4"),
                       transcript=TRANSCRIPT, output=str(self.out_dir / "plain.mp4"))
        self.assert_ok(plain)
        again = str(self.out_dir / "again.mp4")
        media.run([media.ENV.ffmpeg, "-loglevel", "error", "-y", "-i", plain.output_path,
                   "-vf", "subtitles=filename=result.ass", "-an", again], cwd=str(self.out_dir))
        # ASS 시각은 1/100초 단위라 가장자리에서 한 프레임까지 차이 날 수 있다
        for got, want in zip(self.shown(again), burned):
            self.assertTrue(got and want)
            self.assertLessEqual(abs(got[0] - want[0]), 1)
            self.assertLessEqual(abs(got[-1] - want[-1]), 1)

    def test_29_97fps(self):
        self.check("30000/1001")

    def test_no_burn_option_only_exports_files(self):
        ass = media.make_ass("burn.ass", self.LINES)
        out = self.render({"keep": [seg(4, 4)]}, media.make_video(), transcript=TRANSCRIPT, subtitles=ass,
                          opts=dict(burn_subtitles=False))
        self.assert_ok(out)
        self.assertFalse(out.subtitles_burned)
        self.assertEqual(self.shown(out.output_path), ([], []))
        self.assertTrue(os.path.isfile(out.subtitle_paths["srt"]))

    def test_whole_video_with_subtitles(self):
        ass = media.make_ass("burn.ass", self.LINES)
        out = self.render({"keep": [seg(1, 6)]}, media.make_video(), transcript=TRANSCRIPT, subtitles=ass)
        self.assert_ok(out)
        yellow, white_only = self.shown(out.output_path)
        self.assertEqual(yellow, list(range(24, 48)) + list(range(207, 237)))
        self.assertEqual(white_only, list(range(84, 108)))

    def test_missing_or_empty_subtitle_file_renders_without_subtitles(self):
        src = media.make_video()
        out = self.render({"keep": [seg(4, 4)]}, src, subtitles=str(self.out_dir / "없음.ass"))
        self.assert_ok(out)
        self.assertTrue(any("자막 없이" in n for n in out.notices))
        self.assertEqual(out.subtitle_paths, {})
        out = self.render({"keep": [seg(4, 4)]}, src, subtitles=media.make_ass("empty.ass", []))
        self.assert_ok(out)
        self.assertTrue(any("자막 없이" in n for n in out.notices))

    def test_unreadable_subtitle_file_is_an_error(self):
        bad = self.out_dir / "bad.ass"
        bad.write_text("이건 자막이 아닙니다\n", encoding="utf-8")
        out = self.render({"keep": [seg(4, 4)]}, media.make_video(), subtitles=str(bad))
        self.assertFalse(out.ok)
        self.assertEqual(out.error_kind, "subtitle")
        self.assertIn("bad.ass", out.user_message)
        self.assertEqual(os.listdir(self.out_dir), ["bad.ass"])

    def test_subtitle_path_with_spaces_and_quotes(self):
        ass = media.make_ass("자막 파일 'v2' [최종].ass", self.LINES)
        out = self.render({"keep": [seg(4, 4)]}, media.make_video(), transcript=TRANSCRIPT, subtitles=ass)
        self.assert_ok(out)
        self.assertTrue(self.shown(out.output_path)[0])

    def test_exported_files_never_overwrite_the_input_subtitles(self):
        """결과 이름이 자막 파일 이름과 같아도 받은 자막(원본 시간 기준)을 덮어쓰지 않는다."""
        ass = str(self.out_dir / "result.ass")
        shutil.copy(media.make_ass("burn.ass", self.LINES), ass)
        before = Path(ass).read_bytes()
        out = self.render({"keep": [seg(4, 4)]}, media.make_video(), transcript=TRANSCRIPT, subtitles=ass)
        self.assert_ok(out)
        self.assertEqual(Path(ass).read_bytes(), before)
        self.assertEqual(sorted(os.listdir(self.out_dir)),
                         ["result.ass", "result.edited.ass", "result.edited.srt", "result.mp4"])
        self.assertEqual(out.subtitle_paths["ass"], str((self.out_dir / "result.edited.ass").resolve()))

    def test_nonstandard_times_are_read_the_way_libass_reads_them(self):
        """"0:00:07.5"를 libass는 7.05초로 읽는다. 구운 자막과 내보낸 자막이 같은 시각이어야 한다."""
        ass = Path(media.make_ass("odd_time.ass", [(7.0, 8.0, media.HIGHLIGHT)]))
        ass.write_text(ass.read_text(encoding="utf-8").replace("0:00:07.00", "0:00:07.5"), encoding="utf-8")
        out = self.render({"keep": [{"start": 6.0, "end": 9.0}]}, media.make_video(), subtitles=str(ass), opts=NO_PAD)
        self.assert_ok(out)
        yellow, _ = self.shown(out.output_path)
        self.assertEqual(yellow, list(range(32, 60)))   # 7.05초 → 결과 1.05초 = 32번째 프레임부터
        self.assertIn("00:00:01,050 --> 00:00:02,000", Path(out.subtitle_paths["srt"]).read_text(encoding="utf-8"))

    def test_fonts_dir(self):
        font = Path("/System/Library/Fonts/Supplemental/AppleGothic.ttf")
        if not font.is_file():
            self.skipTest("테스트용 글꼴 파일이 없음")
        fonts = self.out_dir / "글꼴 폴더"
        fonts.mkdir()
        shutil.copy(font, fonts / font.name)
        ass = media.make_ass("font.ass", self.LINES, font="AppleGothic")
        out = self.render({"keep": [seg(4, 4)]}, media.make_video(), transcript=TRANSCRIPT, subtitles=ass,
                          opts=dict(fonts_dir=str(fonts)))
        self.assert_ok(out)
        self.assertTrue(self.shown(out.output_path)[0])
        self.assertFalse(any("글꼴" in n for n in out.notices))

    def test_ffmpeg_without_subtitle_filter(self):
        ass = media.make_ass("burn.ass", self.LINES)
        plain = dataclasses.replace(media.ENV, has_subtitles=False)
        with mock.patch("video_editor.render.require_environment", return_value=plain):
            out = self.render({"keep": [seg(4, 4)]}, media.make_video(), subtitles=ass)
            self.assertFalse(out.ok)
            self.assertEqual(out.error_kind, "env")
            self.assertIn("ffmpeg-full", out.user_message)
            # 컷만 하는 요청은 자막 필터 없이도 된다
            self.assert_ok(self.render({"keep": [seg(4, 4)]}, media.make_video()))
            # 굽지 않고 파일만 내보내는 것도 된다
            self.assert_ok(self.render({"keep": [seg(4, 4)]}, media.make_video(), subtitles=ass,
                                       opts=dict(burn_subtitles=False)))


if __name__ == "__main__":
    unittest.main()
