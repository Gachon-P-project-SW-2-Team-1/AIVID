"""타임라인 계산 테스트. FFmpeg 없이 돈다."""
import unittest
from fractions import Fraction

from video_editor import VideoEditorError, build_timeline
from video_editor.timeline import frame_to_sample

FPS30 = Fraction(30)
NTSC = Fraction(30000, 1001)


def transcript(n=10, step=2.0, length=1.5, first=0.5):
    """id 1..n, 구간 사이에 0.5초 틈이 있는 대본."""
    return [{"id": i + 1, "start": first + i * step, "end": first + i * step + length, "text": f"문장 {i + 1}"}
            for i in range(n)]


def keep(tr, a, b):
    by_id = {s["id"]: s for s in tr}
    return {"from_seg": a, "to_seg": b, "start": by_id[a]["start"], "end": by_id[b]["end"]}


def build(plan, duration=25.0, fps=FPS30, tr=None, **kw):
    kw.setdefault("pad_before", 0.0)
    kw.setdefault("pad_after", 0.0)
    return build_timeline(plan, duration, fps, tr, **kw)


class MergeTest(unittest.TestCase):
    def test_transcript_neighbours_merge_and_keep_the_gap(self):
        tr = transcript()
        t = build({"keep": [keep(tr, 3, 3), keep(tr, 4, 4)]}, tr=tr)
        self.assertEqual(len(t.chunks), 1)
        # 3번(4.5~6.0)과 4번(6.5~8.0) 사이의 0.5초 틈이 그대로 들어간다
        self.assertEqual((t.chunks[0].start, t.chunks[0].end), (4.5, 8.0))
        self.assertEqual((t.chunks[0].from_seg, t.chunks[0].to_seg), (3, 4))

    def test_non_neighbours_stay_separate(self):
        tr = transcript()
        t = build({"keep": [keep(tr, 3, 3), keep(tr, 5, 5)]}, tr=tr)
        self.assertEqual(len(t.chunks), 2)

    def test_reordered_neighbours_do_not_merge(self):
        tr = transcript()
        t = build({"keep": [keep(tr, 4, 4), keep(tr, 3, 3)]}, tr=tr)
        self.assertEqual([(c.from_seg, c.out_start) for c in t.chunks], [(4, 0.0), (3, 1.5)])

    def test_without_transcript_only_touching_ranges_merge(self):
        t = build({"keep": [{"start": 1.0, "end": 2.0}, {"start": 2.0, "end": 3.0}, {"start": 3.5, "end": 4.0}]})
        self.assertEqual([(c.start, c.end) for c in t.chunks], [(1.0, 3.0), (3.5, 4.0)])

    def test_planned_ranges_are_not_merged(self):
        tr = transcript()
        t = build({"keep": [keep(tr, 3, 3), keep(tr, 4, 4)]}, tr=tr)
        self.assertEqual([(r["start"], r["end"]) for r in t.planned_ranges], [(4.5, 6.0), (6.5, 8.0)])
        self.assertEqual(len(t.applied_ranges), 1)


class OverlapTest(unittest.TestCase):
    def test_overlapping_ranges_never_repeat_a_frame(self):
        t = build({"keep": [{"start": 5.0, "end": 8.0}, {"start": 1.0, "end": 6.0}]})
        frames = [n for c in t.chunks for n in range(c.start_frame, c.end_frame)]
        self.assertEqual(len(frames), len(set(frames)))
        self.assertEqual(sorted(frames), list(range(30, 240)))

    def test_fully_covered_range_is_dropped_with_notice(self):
        t = build({"keep": [{"start": 1.0, "end": 6.0}, {"start": 2.0, "end": 3.0}]})
        self.assertEqual(len(t.chunks), 1)
        self.assertTrue(any("겹치는" in n for n in t.notices))

    def test_overlapping_transcript_segments(self):
        tr = [{"id": 1, "start": 0.0, "end": 2.2, "text": "a"}, {"id": 2, "start": 2.0, "end": 4.0, "text": "b"},
              {"id": 3, "start": 4.5, "end": 6.0, "text": "c"}]
        t = build({"keep": [keep(tr, 2, 2), keep(tr, 1, 1)]}, tr=tr)
        frames = [n for c in t.chunks for n in range(c.start_frame, c.end_frame)]
        self.assertEqual(len(frames), len(set(frames)))


class PaddingTest(unittest.TestCase):
    def test_padding_is_limited_to_half_the_gap(self):
        tr = transcript()  # 틈 0.5초
        t = build({"keep": [keep(tr, 3, 3)]}, tr=tr, pad_before=1.0, pad_after=1.0)
        c = t.chunks[0]
        # 틈의 절반(4.25, 6.25)에서 멈춘다. 프레임 격자에 맞추므로 반 프레임까지 차이 날 수 있다
        self.assertAlmostEqual(c.start, 4.25, delta=1 / 60 + 1e-9)
        self.assertAlmostEqual(c.end, 6.25, delta=1 / 60 + 1e-9)
        self.assertGreater(c.start, 4.0)  # 2번 구간의 끝
        self.assertLess(c.end, 6.5)       # 4번 구간의 시작

    def test_default_padding(self):
        tr = transcript()
        t = build_timeline({"keep": [keep(tr, 3, 3)]}, 25.0, FPS30, tr)
        c = t.chunks[0]
        self.assertAlmostEqual(c.start, 4.5 - 0.05, delta=1 / 60)
        self.assertAlmostEqual(c.end, 6.0 + 0.15, delta=1 / 60)

    def test_no_speech_is_ever_played_twice(self):
        tr = transcript()
        plan = {"keep": [keep(tr, 6, 6), keep(tr, 5, 5), keep(tr, 2, 3), keep(tr, 9, 10)]}
        t = build(plan, tr=tr, pad_before=5.0, pad_after=5.0)
        frames = [n for c in t.chunks for n in range(c.start_frame, c.end_frame)]
        self.assertEqual(len(frames), len(set(frames)))
        kept = {5, 6, 2, 3, 9, 10}
        for s in tr:  # 버린 구간의 발화가 끼어들지 않는다
            if s["id"] in kept:
                continue
            for c in t.chunks:
                self.assertFalse(c.start < s["end"] - 1e-9 and s["start"] < c.end - 1e-9,
                                 f"버린 구간 {s['id']}이 들어감: {c}")

    def test_ranges_given_as_plain_times_are_not_padded(self):
        """"3초부터 15초까지"처럼 시간을 직접 지정한 구간은 요청한 그대로 자른다."""
        t = build_timeline({"keep": [{"start": 3.0, "end": 15.0}]}, 25.0, FPS30, transcript())
        self.assertEqual((t.chunks[0].start, t.chunks[0].end), (3.0, 15.0))

    def test_padding_stops_at_video_edges(self):
        tr = [{"id": 1, "start": 0.02, "end": 1.0, "text": "a"}, {"id": 2, "start": 9.0, "end": 9.97, "text": "b"},
              {"id": 3, "start": 5.0, "end": 6.0, "text": "c"}]
        tr.sort(key=lambda s: s["start"])
        t = build({"keep": [keep(tr, 1, 1), keep(tr, 2, 2)]}, duration=10.0, tr=tr, pad_before=1.0, pad_after=1.0)
        self.assertEqual(t.chunks[0].start_frame, 0)
        self.assertEqual(max(c.end_frame for c in t.chunks), 300)

    def test_planned_ranges_ignore_padding(self):
        tr = transcript()
        plan = {"keep": [keep(tr, 3, 3), keep(tr, 7, 7)]}
        a = build_timeline(plan, 25.0, FPS30, tr, pad_before=0.0, pad_after=0.0)
        b = build_timeline(plan, 25.0, FPS30, tr, pad_before=0.2, pad_after=0.2)
        self.assertEqual(a.planned_ranges, b.planned_ranges)
        self.assertNotEqual(a.applied_ranges, b.applied_ranges)


class SnapTest(unittest.TestCase):
    def test_rounds_to_nearest_frame(self):
        t = build({"keep": [{"start": 1.016, "end": 2.018}]})  # 30.48 → 30, 60.54 → 61
        self.assertEqual((t.chunks[0].start_frame, t.chunks[0].end_frame), (30, 61))

    def test_minimum_one_frame(self):
        t = build({"keep": [{"start": 1.0, "end": 1.001}]})
        self.assertEqual(t.chunks[0].frames, 1)
        t = build({"keep": [{"start": 9.999, "end": 10.0}]}, duration=10.0)
        self.assertEqual((t.chunks[0].start_frame, t.chunks[0].end_frame), (299, 300))

    def test_ntsc_has_no_cumulative_error(self):
        plan = {"keep": [{"start": i * 0.7 + 0.013, "end": i * 0.7 + 0.413} for i in reversed(range(300))]}
        t = build(plan, duration=300.0, fps=NTSC)
        self.assertEqual(len(t.chunks), 300)
        self.assertEqual(t.total_samples, frame_to_sample(t.total_frames, NTSC))
        position = 0
        for c in t.chunks:
            self.assertEqual(c.out_start_frame, position)
            position += c.frames
            # 구간의 오디오 길이는 영상 길이와 1샘플 이내로 같다
            self.assertLessEqual(abs(c.samples - c.frames * 48000 * 1001 / 30000), 1)

    def test_end_is_clamped_to_last_video_frame(self):
        t = build({"keep": [{"start": 8.0, "end": 99.0}]}, duration=10.0)
        self.assertEqual(t.chunks[0].end_frame, 300)
        self.assertEqual(t.planned_ranges[0]["end"], 10.0)


class WholeVideoTest(unittest.TestCase):
    def test_keeping_everything_in_order_uses_the_whole_video(self):
        tr = transcript(4)
        plan = {"keep": [keep(tr, 1, 2), keep(tr, 3, 4)]}
        t = build(plan, duration=10.0, tr=tr)
        self.assertTrue(t.whole_video)
        self.assertEqual([(c.start_frame, c.end_frame) for c in t.chunks], [(0, 300)])
        # 계획이 요청한 구간은 그대로 보고한다
        self.assertEqual(t.planned_ranges[0]["start"], 0.5)

    def test_reordered_or_partial_plans_are_cut(self):
        tr = transcript(4)
        self.assertFalse(build({"keep": [keep(tr, 3, 4), keep(tr, 1, 2)]}, tr=tr).whole_video)
        self.assertFalse(build({"keep": [keep(tr, 1, 3)]}, tr=tr).whole_video)

    def test_can_be_turned_off(self):
        tr = transcript(4)
        t = build({"keep": [keep(tr, 1, 4)]}, duration=10.0, tr=tr, keep_all_renders_whole=False)
        self.assertFalse(t.whole_video)
        self.assertEqual(t.chunks[0].start, 0.5)


class MappingTest(unittest.TestCase):
    def setUp(self):
        self.t = build({"keep": [{"start": 41.2, "end": 58.0}, {"start": 12.0, "end": 28.5}]}, duration=60.0)

    def test_to_output(self):
        self.assertAlmostEqual(self.t.to_output(42.0), 0.8)
        self.assertAlmostEqual(self.t.to_output(12.5), 16.8 + 0.5)
        self.assertIsNone(self.t.to_output(30.0))
        self.assertIsNone(self.t.to_output(58.0))  # 끝은 포함하지 않는다

    def test_map_span_clips_to_kept_ranges(self):
        self.assertEqual(self.t.map_span(30.0, 35.0), [])
        (a, b), = self.t.map_span(57.0, 59.0)
        self.assertAlmostEqual(a, 15.8)
        self.assertAlmostEqual(b, 16.8)
        self.assertEqual(len(self.t.map_span(20.0, 50.0)), 2)

    def test_totals(self):
        self.assertEqual(self.t.total_frames, 504 + 495)
        self.assertAlmostEqual(self.t.duration, 33.3)
        self.assertEqual(self.t.total_samples, 1598400)


class MultiVideoTest(unittest.TestCase):
    def test_ranges_are_tracked_per_video(self):
        plan = {"keep": [{"video": "b", "start": 1.0, "end": 2.0}, {"video": "a", "start": 1.0, "end": 2.0}]}
        t = build(plan, duration={"a": 10.0, "b": 5.0})
        self.assertEqual([c.video for c in t.chunks], ["b", "a"])
        self.assertAlmostEqual(t.to_output(1.5, "a"), 1.5)
        self.assertAlmostEqual(t.to_output(1.5, "b"), 0.5)
        self.assertEqual(t.applied_ranges[0]["video"], "b")

    def test_same_times_in_different_videos_do_not_merge(self):
        plan = {"keep": [{"video": "a", "start": 1.0, "end": 2.0}, {"video": "b", "start": 2.0, "end": 3.0}]}
        self.assertEqual(len(build(plan, duration={"a": 10.0, "b": 5.0}).chunks), 2)


class OneVideoOfManyTest(unittest.TestCase):
    def test_other_videos_segments_are_not_neighbours(self):
        """대본에는 영상이 둘인데 계획은 하나만 쓴다. 다른 영상의 발화는 이웃이 아니다."""
        tr = [{"id": 1, "video": "b", "start": 0.3, "end": 1.0, "text": "b"},
              {"id": 2, "video": "a", "start": 1.0, "end": 2.0, "text": "a"},
              {"id": 3, "video": "a", "start": 4.0, "end": 5.0, "text": "a"}]
        plan = {"keep": [{"video": "a", "from_seg": 2, "to_seg": 2, "start": 1.0, "end": 2.0}]}
        both = build_timeline(plan, {"a": 10.0, "b": 5.0}, FPS30, tr, pad_before=0.2, pad_after=0.2)
        only = build_timeline(plan, {"a": 10.0}, FPS30, tr, pad_before=0.2, pad_after=0.2)
        self.assertEqual([(c.start, c.end) for c in both.chunks], [(0.8, 2.2)])
        self.assertEqual([(c.start, c.end) for c in only.chunks], [(0.8, 2.2)])


class PlanErrorTest(unittest.TestCase):
    def check(self, plan, text, duration=10.0):
        with self.assertRaises(VideoEditorError) as cm:
            build(plan, duration=duration)
        self.assertEqual(cm.exception.kind, "plan")
        self.assertIn(text, cm.exception.user_message)

    def test_errors(self):
        self.check(None, "딕셔너리")
        self.check({}, "keep")
        self.check({"keep": []}, "keep")
        self.check({"keep": [{"start": "1", "end": 2}]}, "숫자")
        self.check({"keep": [{"start": True, "end": 2}]}, "숫자")
        self.check({"keep": [{"start": float("nan"), "end": 2}]}, "올바른 숫자")
        self.check({"keep": [{"start": 3, "end": 2}]}, "작아야")
        self.check({"keep": [{"start": 10.0, "end": 12.0}]}, "범위 밖")
        self.check({"keep": [{"start": 10.0, "end": 12.0}, {"start": 11.0, "end": 12.0}]}, "범위 밖")
        self.check({"keep": [{"start": 1, "end": 2}]}, "video", duration={"a": 5.0, "b": 5.0})
        self.check({"keep": [{"video": "c", "start": 1, "end": 2}]}, "입력에 없습니다", duration={"a": 5.0, "b": 5.0})

    def test_ranges_past_the_end_are_dropped_when_others_remain(self):
        """오디오가 영상보다 길면 대본에 영상이 끝난 뒤의 발화가 있을 수 있다."""
        t = build({"keep": [{"start": 1.0, "end": 2.0}, {"start": 10.5, "end": 11.0}]}, duration=10.0)
        self.assertEqual([(c.start, c.end) for c in t.chunks], [(1.0, 2.0)])
        self.assertTrue(any("끝난 뒤" in n for n in t.notices))
        self.assertEqual(len(t.planned_ranges), 1)

    def test_keeping_everything_is_still_whole_when_the_last_segment_is_past_the_end(self):
        tr = [{"id": 1, "start": 1.0, "end": 2.0, "text": "a"}, {"id": 2, "start": 10.5, "end": 11.0, "text": "b"}]
        t = build({"keep": [keep(tr, 1, 1), keep(tr, 2, 2)]}, duration=10.0, tr=tr)
        self.assertTrue(t.whole_video)
        self.assertEqual([(c.start_frame, c.end_frame) for c in t.chunks], [(0, 300)])

    def test_a_different_transcript_is_not_trusted(self):
        """계획을 만든 대본이 아닌 대본을 넘기면 구간 번호를 믿지 않고 시간만 쓴다."""
        tr = transcript()
        other = [{**s, "start": s["start"] + 3.0, "end": s["end"] + 3.0} for s in tr]
        plan = {"keep": [keep(tr, 3, 3), keep(tr, 4, 4)]}
        t = build_timeline(plan, 30.0, FPS30, other)
        self.assertEqual([(c.start, c.end) for c in t.chunks], [(4.5, 6.0), (6.5, 8.0)])
        self.assertIsNone(t.chunks[0].from_seg)

    def test_single_source_ignores_video_name(self):
        t = build({"keep": [{"video": "a", "start": 1, "end": 2}]})
        self.assertEqual(len(t.chunks), 1)


if __name__ == "__main__":
    unittest.main()
