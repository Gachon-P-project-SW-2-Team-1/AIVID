"""입력 종류별 테스트: 특이한 영상, 잘못된 입력, 여러 영상, 오디오 추출."""
import os
import shutil
import unittest
from fractions import Fraction
from pathlib import Path

from tests import media
from tests.test_render import AAC_FRAME, NO_PAD, SYNC_TOLERANCE, RenderCase
from video_editor import RenderOptions, VideoEditorError, build_timeline, extract_audio, probe, render

CUT = {"keep": [{"start": 6.0, "end": 8.0}, {"start": 1.0, "end": 2.5}]}
CUT_FRAMES = list(range(180, 240)) + list(range(30, 75))


@unittest.skipUnless(media.ENV.ok, "FFmpeg가 없어 건너뜀")
class ProbeTest(unittest.TestCase):
    def test_basic(self):
        info = probe(media.make_video())
        self.assertEqual((info.width, info.height, info.fps, info.total_frames), (media.WIDTH, media.HEIGHT, 30, 360))
        self.assertAlmostEqual(info.duration, 12.0, places=3)
        self.assertTrue(info.has_audio)
        self.assertFalse(info.is_vfr or info.is_hdr)
        self.assertEqual((info.video_codec, info.audio_codec, info.rotation), ("h264", "aac", 0))

    def test_ntsc(self):
        info = probe(media.make_video("src_30000_1001.mp4", fps="30000/1001"))
        self.assertEqual((info.fps, info.total_frames), (Fraction(30000, 1001), 360))

    def test_choose_fps(self):
        from video_editor.probe import choose_fps
        F = Fraction
        self.assertEqual(choose_fps(F(30), F(30)), (F(30), False))
        self.assertEqual(choose_fps(F(30000, 1001), F(2997, 100)), (F(30000, 1001), False))
        self.assertEqual(choose_fps(F(90000), F(2985, 100)), (F(30000, 1001), True))   # 폰의 가변 프레임레이트
        self.assertEqual(choose_fps(F(90000), F(2999, 100)), (F(30), True))
        self.assertEqual(choose_fps(F(60), F(143, 10)), (F(143, 10), True))       # 화면 녹화
        self.assertEqual(choose_fps(F(30), F(600)), (F(30), False))               # 엉뚱한 평균값
        self.assertEqual(choose_fps(F(240), F(240)), (F(120), False))             # 상한
        self.assertEqual(choose_fps(None, None), (F(30), True))
        self.assertEqual(choose_fps(F(10), F(10)), (F(10), False))

    def test_unreadable_files(self):
        work = media.workdir()
        (work / "손상.mp4").write_bytes(os.urandom(50_000))
        (work / "글.mp4").write_text("영상이 아닙니다", encoding="utf-8")
        (work / "빈.mp4").write_bytes(b"")
        cut = work / "잘린.mp4"
        cut.write_bytes(Path(media.make_video()).read_bytes()[:3000])
        audio_only = media.derive(media.make_video(), "audio_only.m4a", ["-vn", "-c:a", "copy"])
        for path in ["손상.mp4", "글.mp4", "빈.mp4", "잘린.mp4", "없음.mp4", audio_only]:
            with self.assertRaises(VideoEditorError, msg=path) as cm:
                probe(work / path)
            self.assertEqual(cm.exception.kind, "input", path)
            self.assertIn(Path(path).name, cm.exception.user_message)


class OddInputTest(RenderCase):
    def test_rotated_phone_video(self):
        src = media.derive(media.make_video(), "rotated.mp4", ["-c", "copy"], ["-display_rotation", "90"])
        info = probe(src)
        self.assertEqual((info.width, info.height), (media.HEIGHT, media.WIDTH))
        self.assertIn(info.rotation, (90, 270))
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        v = media.stream_info(out.output_path)["video"]
        self.assertEqual((int(v["width"]), int(v["height"])), (media.HEIGHT, media.WIDTH))
        self.assertEqual(int(v["nb_read_frames"]), len(CUT_FRAMES))
        self.assertFalse(v.get("side_data_list"))   # 회전은 화면에 반영되고 메타데이터는 남지 않는다

    def test_variable_frame_rate(self):
        # 7프레임마다 한 장씩 빠진 가변 프레임레이트 영상
        src = media.derive(media.make_video(), "vfr.mp4", [
            "-vf", "select='not(eq(mod(n\\,7)\\,3))'", "-fps_mode", "vfr",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy"])
        info = probe(src)
        self.assertTrue(info.is_vfr)
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertTrue(any("가변 프레임레이트" in n for n in out.notices))
        fps = info.fps
        want = sum(round(r["end"] * fps) - round(r["start"] * fps) for r in out.applied_ranges)
        v = media.stream_info(out.output_path)["video"]
        self.assertEqual(int(v["nb_read_frames"]), want)
        self.assertEqual(Fraction(v["r_frame_rate"]), Fraction(v["avg_frame_rate"]))  # 고정으로 바뀜
        # 내용도 맞는 시각의 것이다: 빠진 프레임은 바로 앞 프레임으로 채워지므로 원본 번호와 1 이내
        got = media.frame_numbers(out.output_path)
        first_chunk = round(out.applied_ranges[0]["out_end"] * fps)
        self.assertGreater(first_chunk, 45)
        for k, n in enumerate(got[:first_chunk]):
            self.assertLessEqual(abs(n - (out.applied_ranges[0]["start"] * 30 + k * 30 / float(fps))), 1.5, f"결과 프레임 {k}")
        self.assert_sync(out, CUT, info)

    def assert_sync(self, out, plan, info, audio_offset=0.0):
        timeline = build_timeline(plan, info.duration, info.fps, pad_before=0, pad_after=0)
        samples = media.audio_samples(out.output_path)
        self.assertLessEqual(abs(len(samples) - timeline.total_samples), AAC_FRAME)
        onsets = media.beep_onsets(samples)
        want = media.expected_onsets(timeline.chunks, audio_offset)
        self.assertTrue(want)
        for t in want:
            nearest = min(onsets, key=lambda o: abs(o - t))
            self.assertLess(abs(nearest - t), SYNC_TOLERANCE, f"{t:.4f}초의 비프가 {nearest:.4f}초에 있음")

    def test_no_audio_gets_a_silent_track(self):
        src = media.make_video("silent.mp4", audio=False)
        self.assertFalse(probe(src).has_audio)
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertTrue(any("무음" in n for n in out.notices))
        self.assertEqual(media.frame_numbers(out.output_path), CUT_FRAMES)
        samples = media.audio_samples(out.output_path)
        self.assertLessEqual(abs(len(samples) - len(CUT_FRAMES) * 1600), AAC_FRAME)
        self.assertEqual(max(map(abs, samples)), 0)

    def test_audio_that_starts_late_stays_in_sync(self):
        # 오디오가 0.37초 늦게 시작한다. 파일 시각으로 비프는 0.37 + 0.5k초에 있다
        src = media.make_video("late_audio.mp4", audio_offset=0.37)
        info = probe(src)
        self.assertAlmostEqual(info.audio_start, 0.37, delta=0.03)
        plan = {"keep": [{"start": 6.0, "end": 8.0}, {"start": 0.0, "end": 2.5}]}
        out = self.render(plan, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertEqual(media.frame_numbers(out.output_path), list(range(180, 240)) + list(range(0, 75)))
        self.assert_sync(out, plan, info, audio_offset=0.37)

    def test_video_that_starts_late_stays_in_sync(self):
        # 영상이 0.5초 늦게 시작한다. 앞의 빈 부분은 첫 프레임으로 채운다
        base = media.make_video()
        src = media.derive(base, "late_video.mp4", ["-i", base, "-map", "0:v", "-map", "1:a", "-c", "copy"],
                           ["-itsoffset", "0.5"])
        info = probe(src)
        self.assertAlmostEqual(info.video_start, 0.5, delta=0.02)
        plan = {"keep": [{"start": 6.0, "end": 8.0}, {"start": 0.0, "end": 2.0}]}
        out = self.render(plan, src, opts=NO_PAD)
        self.assert_ok(out)
        got = media.frame_numbers(out.output_path)
        self.assertEqual(got[:60], list(range(165, 225)))          # 파일 시각 6.0초 = 영상의 5.5초
        self.assertEqual(got[60:75], [0] * 15)                     # 영상이 시작하기 전
        self.assertEqual(got[75:], list(range(0, 45)))
        self.assert_sync(out, plan, info)

    def test_audio_longer_than_video(self):
        src = media.make_video("long_audio.mp4", audio_extra=2.0)
        info = probe(src)
        self.assertAlmostEqual(info.duration, 12.0, places=2)
        self.assertGreater(info.container_duration, 13.5)
        out = self.render({"keep": [{"start": 11.0, "end": 13.5}]}, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertEqual(media.frame_numbers(out.output_path), list(range(330, 360)))   # 영상 끝에서 끝난다
        out = self.render({"keep": [{"start": 12.5, "end": 13.5}]}, src)
        self.assertEqual((out.ok, out.error_kind), (False, "plan"))
        self.assertIn("범위 밖", out.user_message)

    def test_avi(self):
        src = media.make_video("clip.avi", container_args=("-c:v", "mpeg4", "-q:v", "3", "-c:a", "pcm_s16le"))
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertEqual(media.frame_numbers(out.output_path), CUT_FRAMES)
        self.assert_sync(out, CUT, probe(src))

    def test_full_range_video(self):
        """폰·웹캠 영상에 흔한 풀레인지(yuvj420p)와 MJPEG AVI. 결과는 표준 범위 yuv420p여야 한다."""
        full = media.make_video("full_range.mp4", container_args=(
            "-vf", "scale=out_range=pc", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuvj420p",
            "-color_range", "pc", "-c:a", "aac"))
        mjpeg = media.make_video("mjpeg.avi", container_args=("-c:v", "mjpeg", "-q:v", "3", "-c:a", "pcm_s16le"))
        for src in (full, mjpeg):
            self.assertEqual(media.stream_info(src)["video"]["pix_fmt"], "yuvj420p", src)
            out = self.render(CUT, src, opts=NO_PAD)
            self.assert_ok(out)
            v = media.stream_info(out.output_path)["video"]
            self.assertEqual(v["pix_fmt"], "yuv420p", src)
            self.assertNotEqual(v.get("color_range"), "pc", src)
            self.assertEqual(media.frame_numbers(out.output_path), CUT_FRAMES, src)

    def test_mpeg_ts_is_cut_on_the_right_frames(self):
        """MPEG-TS는 탐색이 부정확해서 그대로 자르면 구간 앞부분이 멈춘 화면이 된다."""
        src = media.make_video("clip.ts", container_args=(
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "60", "-c:a", "aac", "-f", "mpegts"))
        info = probe(src)
        self.assertIn("mpegts", info.format_name)
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        got = media.frame_numbers(out.output_path)
        self.assertEqual(len(got), len(CUT_FRAMES))
        self.assertEqual(len(set(got)), len(got))                 # 멈춘(반복된) 프레임이 없다
        shift = got[0] - CUT_FRAMES[0]                            # 컨테이너 시작 기준이라 일정하게 밀릴 수 있다
        self.assertLessEqual(abs(shift), 3)
        self.assertEqual(got, [n + shift for n in CUT_FRAMES])
        self.assertEqual(os.listdir(self.out_dir), ["result.mp4"])

    def test_mkv_with_audio_longer_than_video(self):
        src = media.derive(media.make_video("long_audio.mp4", audio_extra=2.0), "long_audio.mkv", ["-c", "copy"])
        self.assertAlmostEqual(probe(src).duration, 12.0, delta=0.05)
        out = self.render({"keep": [{"start": 11.0, "end": 13.5}]}, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertEqual(media.frame_numbers(out.output_path), list(range(330, 360)))

    def test_avi_with_a_wrong_average_frame_rate(self):
        """H.264를 AVI에 복사하면 평균 프레임레이트가 엉뚱하게 적힌다. 원래 프레임레이트를 따라야 한다."""
        src = media.derive(media.make_video(), "h264.avi", ["-c:v", "copy", "-c:a", "pcm_s16le"])
        info = probe(src)
        self.assertEqual((info.fps, info.is_vfr), (30, False))
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertEqual(len(media.frame_numbers(out.output_path)), len(CUT_FRAMES))

    def test_non_square_pixels(self):
        src = media.make_video("sar.mp4", container_args=(
            "-vf", "setsar=4/3", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac"))
        info = probe(src)
        self.assertEqual((info.width, info.height), (512, 216))
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        v = media.stream_info(out.output_path)["video"]
        self.assertEqual((int(v["width"]), int(v["height"]), v.get("sample_aspect_ratio", "1:1")), (512, 216, "1:1"))
        self.assertEqual(media.frame_numbers(out.output_path), CUT_FRAMES)

    def test_mov_and_mkv(self):
        base = media.make_video()
        for name in ("clip.mov", "clip.mkv"):
            src = media.derive(base, name, ["-c", "copy"])
            out = self.render(CUT, src, opts=NO_PAD)
            self.assert_ok(out)
            self.assertEqual(media.frame_numbers(out.output_path), CUT_FRAMES, name)

    def test_odd_resolution_is_made_even(self):
        src = media.make_video("odd.mp4", size=(385, 217),
                               container_args=("-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv444p",
                                               "-c:a", "aac"))
        info = probe(src)
        self.assertEqual((info.width, info.height), (384, 216))
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        v = media.stream_info(out.output_path)["video"]
        self.assertEqual((int(v["width"]), int(v["height"]), v["pix_fmt"]), (384, 216, "yuv420p"))
        self.assertEqual(media.frame_numbers(out.output_path), CUT_FRAMES)

    def test_ten_bit_video(self):
        src = media.make_video("tenbit.mp4", container_args=(
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-c:a", "aac"))
        self.assertTrue(probe(src).is_hdr)
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertTrue(any("HDR" in n for n in out.notices))
        self.assertEqual(media.stream_info(out.output_path)["video"]["pix_fmt"], "yuv420p")
        self.assertEqual(media.frame_numbers(out.output_path), CUT_FRAMES)

    def test_extra_streams_are_dropped(self):
        # 오디오 2개(두 번째는 5.1채널) + 자막 트랙. 첫 번째 오디오만 쓴다
        base = media.make_video()
        srt = media.workdir() / "soft.srt"
        srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nsoft\n", encoding="utf-8")
        src = media.derive(base, "multi.mkv", [
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=5.1:d=12", "-i", str(srt),
            "-map", "0:v", "-map", "0:a", "-map", "1:a", "-map", "2:s",
            "-c:v", "copy", "-c:a", "aac", "-c:s", "srt"])
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        info = media.stream_info(out.output_path)
        self.assertEqual(int(info["format"]["nb_streams"]), 2)
        self.assert_sync(out, CUT, probe(src))   # 비프가 있는 첫 번째 오디오가 들어갔다

    def test_file_names_with_korean_spaces_and_quotes(self):
        src = str(media.workdir() / "한글 영상 'a' \"b\" [1].mp4")
        shutil.copy(media.make_video(), src)
        self.out = str(self.out_dir / "결과 영상 'x' #1.mp4")
        out = self.render(CUT, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertEqual(media.frame_numbers(out.output_path), CUT_FRAMES)
        self.assertEqual(os.listdir(self.out_dir), ["결과 영상 'x' #1.mp4"])


class BadInputTest(RenderCase):
    def fails(self, kind, text, *args, **kw):
        out = self.render(*args, **kw)
        self.assertFalse(out.ok)
        self.assertEqual(out.error_kind, kind, out.user_message)
        self.assertIn(text, out.user_message)
        self.assertEqual(os.listdir(self.out_dir), [])   # 아무것도 남기지 않는다
        return out

    def test_input_errors(self):
        work = media.workdir()
        (work / "깨진.mp4").write_bytes(os.urandom(20_000))
        self.fails("input", "찾을 수 없습니다", CUT, str(work / "없는 영상.mp4"))
        self.fails("input", "깨진.mp4", CUT, str(work / "깨진.mp4"))
        self.fails("input", "지정되지", CUT, {})
        self.fails("input", "sources", CUT, {"a": 3})

    def test_plan_errors(self):
        src = media.make_video()
        self.fails("plan", "keep", {}, src)
        self.fails("plan", "딕셔너리", None, src)
        self.fails("plan", "범위 밖", {"keep": [{"start": 12.0, "end": 15.0}]}, src)
        self.fails("plan", "작아야", {"keep": [{"start": 5.0, "end": 5.0}]}, src)
        self.fails("plan", "대본 형식", CUT, src, transcript=[{"start": 1}])
        self.fails("plan", "입력에 없습니다", {"keep": [{"video": "c", "start": 1, "end": 2}]},
                   {"a": src, "b": src})

    def test_output_errors(self):
        src = media.make_video()
        self.out = str(self.out_dir / "result.mov")
        self.fails("plan", ".mp4", CUT, src)
        out = render(CUT, src, output=src)
        self.assertEqual((out.ok, out.error_kind), (False, "plan"))
        self.assertTrue(media.decodes_cleanly(src))   # 원본은 그대로다
        # 계획이 쓰지 않는 영상도 덮어쓰지 않는다
        other = str(self.out_dir / "other.mp4")
        shutil.copy(src, other)
        out = render({"keep": [{"video": "a", "start": 1, "end": 2}]}, {"a": src, "b": other}, output=other)
        self.assertEqual((out.ok, out.error_kind), (False, "plan"))
        self.assertEqual(len(media.frame_numbers(other)), 360)
        os.remove(other)
        blocker = self.out_dir.parent / "blocker.txt"
        blocker.write_text("x")
        out = render(CUT, src, output=str(blocker / "sub" / "result.mp4"))
        self.assertEqual((out.ok, out.error_kind), (False, "disk"))

    def test_render_never_raises(self):
        src = media.make_video()
        for args in [(object(), object()), (CUT, 123), ({"keep": [None]}, src),
                     ({"keep": [{"video": ["a"], "start": 1, "end": 2}]}, {"a": src, "b": src})]:
            out = render(*args, output=self.out)
            self.assertFalse(out.ok)
            self.assertIn(out.error_kind, ("input", "plan"))
            self.assertTrue(out.user_message)
        out = render(CUT, src, output=None)
        self.assertEqual((out.ok, out.error_kind), (False, "plan"))

    def test_ranges_past_the_end_of_the_video_are_skipped(self):
        src = media.make_video("long_audio.mp4", audio_extra=2.0)   # 영상 12초, 오디오 14초
        out = self.render({"keep": [{"start": 1.0, "end": 2.0}, {"start": 12.5, "end": 13.5}]}, src, opts=NO_PAD)
        self.assert_ok(out)
        self.assertEqual(media.frame_numbers(out.output_path), list(range(30, 60)))
        self.assertTrue(any("끝난 뒤" in n for n in out.notices))


class MultiVideoTest(RenderCase):
    def test_videos_with_different_shapes_are_joined(self):
        a = media.make_video()                                              # 384x216, 30fps
        b = media.make_video("tall.mp4", fps="25", seconds=6.0, size=(216, 384))   # 세로, 25fps
        plan = {"keep": [{"video": "b", "start": 1.0, "end": 2.0}, {"video": "a", "start": 3.0, "end": 4.0},
                         {"video": "b", "start": 4.0, "end": 5.0}]}
        out = self.render(plan, {"a": a, "b": b}, opts=NO_PAD)
        self.assert_ok(out)
        # 규격은 처음 재생되는 영상(b)을 따른다
        self.assertEqual((out.width, out.height, out.fps, out.frames), (216, 384, 25.0, 75))
        info = media.stream_info(out.output_path)
        self.assertEqual(int(info["video"]["nb_read_frames"]), 75)
        got = media.frame_numbers(out.output_path)
        self.assertEqual(got[:25], list(range(25, 50)))
        self.assertEqual(got[50:], list(range(100, 125)))
        # 가운데는 30fps 영상 a를 25fps로 바꾸고 좌우(위아래)에 여백을 넣은 것. 내용이 a의 3~4초인지 확인한다
        middle = str(self.out_dir / "middle.mp4")
        media.run([media.ENV.ffmpeg, "-loglevel", "error", "-y", "-i", out.output_path,
                   "-vf", "trim=start_frame=25:end_frame=50,crop=216:120:0:132", "-an", middle])
        for k, n in enumerate(media.frame_numbers(middle)):
            self.assertLessEqual(abs(n - (90 + k * 30 / 25)), 1, f"가운데 구간 프레임 {k}")
        self.assertTrue(any("해상도" in n for n in out.notices))
        self.assertTrue(media.decodes_cleanly(out.output_path))
        self.assertLessEqual(abs(len(media.audio_samples(out.output_path)) - 3 * 48000), AAC_FRAME)
        self.assertEqual([r["video"] for r in out.applied_ranges], ["b", "a", "b"])

    def test_unused_source_is_not_opened(self):
        plan = {"keep": [{"video": "a", "start": 1.0, "end": 2.0}]}
        out = self.render(plan, {"a": media.make_video(), "b": "/없는/영상.mp4"}, opts=NO_PAD)
        self.assert_ok(out)

    @unittest.skipUnless(media.ENV.has_subtitles, "자막 필터가 없어 건너뜀")
    def test_subtitles_per_video(self):
        a = media.make_video()
        b = media.make_video("tall.mp4", fps="25", seconds=6.0, size=(216, 384))
        ass_a = media.make_ass("a.ass", [(3.2, 3.8, media.HIGHLIGHT)])
        ass_b = media.make_ass("b.ass", [(1.2, 1.6, media.HIGHLIGHT)], size=(216, 384), font_size=24)
        plan = {"keep": [{"video": "b", "start": 1.0, "end": 2.0}, {"video": "a", "start": 3.0, "end": 4.0}]}
        out = self.render(plan, {"a": a, "b": b}, subtitles={"a": ass_a, "b": ass_b}, opts=NO_PAD)
        self.assert_ok(out)
        yellow = [i for i, (y, _) in enumerate(media.text_pixels(out.output_path)) if y > 10]
        # b의 1.2~1.6초 → 결과 0.2~0.6초(5~14프레임), a의 3.2~3.8초 → 결과 1.2~1.8초(30~44프레임)
        self.assertEqual(yellow, list(range(5, 15)) + list(range(30, 45)))
        srt = Path(out.subtitle_paths["srt"]).read_text(encoding="utf-8")
        self.assertIn("00:00:00,200 --> 00:00:00,600", srt)
        self.assertIn("00:00:01,200 --> 00:00:01,800", srt)
        single = self.render(plan, {"a": a, "b": b}, subtitles=ass_a)
        self.assertEqual((single.ok, single.error_kind), (False, "subtitle"))
        # 계획이 쓰지 않는 영상의 자막이 다른 영상에 구워지면 안 된다
        only_a = {"keep": [{"video": "a", "start": 3.0, "end": 4.0}]}
        out = self.render(only_a, {"a": a, "b": b}, subtitles={"b": ass_a}, opts=NO_PAD)
        self.assert_ok(out)
        self.assertFalse(out.subtitles_burned)
        self.assertEqual(max(y for y, _ in media.text_pixels(out.output_path)), 0)


@unittest.skipUnless(media.ENV.ok, "FFmpeg가 없어 건너뜀")
class ExtractAudioTest(unittest.TestCase):
    def setUp(self):
        self.out = str(media.workdir() / f"{self.id().split('.')[-1]} 오디오.wav")

    def test_makes_16k_mono_wav(self):
        out = extract_audio(media.make_video(), self.out)
        self.assertTrue(out.ok, out.user_message)
        self.assertAlmostEqual(out.duration, 12.0, delta=0.05)
        a = media.stream_info(self.out)["audio"]
        self.assertEqual((a["codec_name"], a["sample_rate"], int(a["channels"])), ("pcm_s16le", "16000", 1))

    def test_time_origin_is_the_start_of_the_file(self):
        """오디오가 늦게 시작하는 파일도 파일 시작이 0초다. STT 시간과 컷 시간이 일치한다."""
        out = extract_audio(media.make_video("late_audio.mp4", audio_offset=0.37), self.out)
        self.assertTrue(out.ok, out.user_message)
        onsets = media.beep_onsets(media.audio_samples(self.out))
        self.assertAlmostEqual(onsets[0], 0.37, delta=0.005)
        self.assertAlmostEqual(onsets[5], 0.37 + 2.5, delta=0.005)

    def test_errors(self):
        out = extract_audio(media.make_video("silent.mp4", audio=False), self.out)
        self.assertEqual((out.ok, out.error_kind), (False, "input"))
        self.assertIn("오디오가 없는", out.user_message)
        out = extract_audio("/없는/영상.mp4", self.out)
        self.assertEqual((out.ok, out.error_kind), (False, "input"))
        out = extract_audio(media.make_video(), self.out, sample_rate=0)
        self.assertEqual((out.ok, out.error_kind), (False, "input"))
        self.assertFalse(os.path.exists(self.out))


if __name__ == "__main__":
    unittest.main()
