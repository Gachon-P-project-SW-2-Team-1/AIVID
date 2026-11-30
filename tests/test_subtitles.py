"""자막 시간 맞추기 테스트. FFmpeg 없이 돈다."""
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from video_editor import VideoEditorError, build_timeline
from video_editor import subtitles as subs

HEADER = """[Script Info]
; 주석 줄
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour
Style: Default,Pretendard,48,&H00FFFFFF

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
LINES = [
    "Dialogue: 0,0:00:42.00,0:00:43.00,Default,,0,0,0,,여기서 {\\c&H00E6FF&\\b1}전원 버튼{\\r}을 누릅니다, 그리고 기다립니다",
    "Dialogue: 0,0:00:12.50,0:00:14.00,Default,,0,0,0,,첫째 줄\\N둘째 줄",
    "Comment: 0,0:00:13.00,0:00:14.00,Default,,0,0,0,,주석은 그대로 둔다",
    "Dialogue: 0,0:00:30.00,0:00:31.00,Default,,0,0,0,,잘려 나갈 줄",
    "Dialogue: 1,0:00:57.50,0:00:59.00,Default,,0,0,0,,{\\fs96}끝에 걸친 줄",
]


class SubtitleCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        # 발표 영상의 예: [41.2~58.0] 다음에 [12.0~28.5]
        self.timeline = build_timeline(
            {"keep": [{"start": 41.2, "end": 58.0}, {"start": 12.0, "end": 28.5}]}, 60.0, Fraction(30),
            pad_before=0, pad_after=0)

    def write(self, text, name="in.ass", encoding="utf-8"):
        p = self.dir / name
        p.write_bytes(text.encode(encoding))
        return str(p)

    def load(self, lines=LINES, **kw):
        return subs.load_ass(self.write(HEADER + "\n".join(lines) + "\n", **kw))


class LoadTest(SubtitleCase):
    def test_reads_dialogues(self):
        ass = self.load()
        self.assertEqual(len(ass.dialogues), 4)
        self.assertEqual((ass.dialogues[0].start, ass.dialogues[0].end), (42.0, 43.0))
        self.assertTrue(ass.dialogues[0].text.endswith("그리고 기다립니다"))  # 문구 안의 쉼표 보존

    def test_reads_bom_and_crlf_and_utf16(self):
        text = HEADER + "\n".join(LINES) + "\n"
        for name, data in [("bom.ass", text.encode("utf-8-sig")),
                           ("crlf.ass", text.replace("\n", "\r\n").encode("utf-8")),
                           ("u16.ass", text.encode("utf-16"))]:
            (self.dir / name).write_bytes(data)
            self.assertEqual(len(subs.load_ass(self.dir / name).dialogues), 4, name)

    def test_cp949_without_bom(self):
        text = HEADER + "\n".join(LINES) + "\n"
        for extra in ("", "가", "가나", "가나다 "):   # 길이가 짝수든 홀수든
            ass = subs.load_ass(self.write(text + f"Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{extra}끝\n",
                                           "cp949.ass", encoding="cp949"))
            self.assertEqual(len(ass.dialogues), 5)
            self.assertTrue(ass.dialogues[-1].text.endswith("끝"))

    def test_format_order_is_respected(self):
        text = HEADER.replace("Layer, Start, End, Style", "Layer, Style, Start, End")
        ass = subs.load_ass(self.write(text + "Dialogue: 0,Default,0:00:01.00,0:00:02.50,,0,0,0,,문구\n"))
        self.assertEqual((ass.dialogues[0].start, ass.dialogues[0].end), (1.0, 2.5))

    def test_empty_events_is_not_an_error(self):
        self.assertEqual(self.load(lines=[]).dialogues, [])

    def test_rejects_non_ass_files(self):
        cases = {
            "srt.ass": "1\n00:00:01,000 --> 00:00:02,000\n자막\n",
            "bad_time.ass": HEADER + "Dialogue: 0,1.5,2.5,Default,,0,0,0,,문구\n",
            "short.ass": HEADER + "Dialogue: 0,0:00:01.00\n",
            "bad_format.ass": HEADER.replace("Start, End", "Begin, Finish") + LINES[0] + "\n",
        }
        for name, text in cases.items():
            with self.assertRaises(VideoEditorError, msg=name) as cm:
                subs.load_ass(self.write(text, name))
            self.assertEqual(cm.exception.kind, "subtitle")
            self.assertIn(name, cm.exception.user_message)
        (self.dir / "bin.ass").write_bytes(bytes(range(256)) * 20)
        with self.assertRaises(VideoEditorError):
            subs.load_ass(self.dir / "bin.ass")
        with self.assertRaises(VideoEditorError):
            subs.load_ass(self.dir / "없는 파일.ass")


class RemapTest(SubtitleCase):
    def test_times_follow_the_cut(self):
        events = subs.remap([self.load()], self.timeline)
        got = [(round(e.start, 3), round(e.end, 3), e.source.text[:6]) for e in events]
        self.assertEqual(got, [
            (0.8, 1.8, "여기서 {\\"),      # 42.0~43.0 → 0.8~1.8
            (16.3, 16.8, "{\\fs96"),      # 57.5~59.0은 58.0에서 잘린다
            (17.3, 18.8, "첫째 줄\\N"),    # 12.5~14.0 → 16.8 + 0.5
        ])

    def test_written_ass_changes_only_times(self):
        ass = self.load()
        out = self.dir / "out.ass"
        subs.write_ass(subs.remap([ass], self.timeline), [ass], out)
        text = out.read_text(encoding="utf-8-sig")
        self.assertTrue(text.startswith(HEADER))
        body = text[len(HEADER):].splitlines()
        self.assertEqual(body, [
            "Dialogue: 0,0:00:00.80,0:00:01.80,Default,,0,0,0,,여기서 {\\c&H00E6FF&\\b1}전원 버튼{\\r}을 누릅니다, 그리고 기다립니다",
            "Dialogue: 1,0:00:16.30,0:00:16.80,Default,,0,0,0,,{\\fs96}끝에 걸친 줄",
            "Dialogue: 0,0:00:17.30,0:00:18.80,Default,,0,0,0,,첫째 줄\\N둘째 줄",
            "Comment: 0,0:00:13.00,0:00:14.00,Default,,0,0,0,,주석은 그대로 둔다",
        ])
        # 다시 읽을 수 있다
        self.assertEqual(len(subs.load_ass(out).dialogues), 3)

    def test_written_srt_has_plain_text(self):
        ass = self.load()
        out = self.dir / "out.srt"
        subs.write_srt(subs.remap([ass], self.timeline), out)
        self.assertEqual(out.read_text(encoding="utf-8"), (
            "1\n00:00:00,800 --> 00:00:01,800\n여기서 전원 버튼을 누릅니다, 그리고 기다립니다\n\n"
            "2\n00:00:16,300 --> 00:00:16,800\n끝에 걸친 줄\n\n"
            "3\n00:00:17,300 --> 00:00:18,800\n첫째 줄\n둘째 줄\n"
        ))

    def test_everything_cut_away(self):
        ass = self.load(lines=[LINES[3]])
        events = subs.remap([ass], self.timeline)
        self.assertEqual(events, [])
        subs.write_ass(events, [ass], self.dir / "o.ass")
        subs.write_srt(events, self.dir / "o.srt")
        self.assertEqual(subs.load_ass(self.dir / "o.ass").dialogues, [])
        self.assertEqual((self.dir / "o.srt").read_text(encoding="utf-8"), "")

    def test_sections_after_events_are_kept(self):
        ass = subs.load_ass(self.write(HEADER + LINES[0] + "\n\n[Fonts]\nfontname: a.ttf\n"))
        subs.write_ass(subs.remap([ass], self.timeline), [ass], self.dir / "o.ass")
        text = (self.dir / "o.ass").read_text(encoding="utf-8-sig")
        self.assertLess(text.index("Dialogue:"), text.index("[Fonts]"))
        self.assertIn("fontname: a.ttf", text)


class FormatTest(unittest.TestCase):
    def test_times(self):
        self.assertEqual(subs.parse_time("1:02:03.45"), 3723.45)
        # libass와 같게: 소수점 뒤는 자릿수와 상관없이 1/100초 단위
        self.assertEqual(subs.parse_time("0:00:02.5"), 2.05)
        self.assertEqual(subs.parse_time("0:00:02.500"), 7.0)
        self.assertEqual(subs.parse_time("0:00:02"), 2.0)
        self.assertIsNone(subs.parse_time("12.5"))
        self.assertEqual(subs.format_ass_time(3723.456), "1:02:03.46")
        self.assertEqual(subs.format_ass_time(59.999), "0:01:00.00")
        self.assertEqual(subs.format_srt_time(3723.4567), "01:02:03,457")
        self.assertEqual(subs.format_srt_time(-1), "00:00:00,000")

    def test_plain_text(self):
        self.assertEqual(subs.plain_text("{\\an8}위{\\r} \\N 아래\\h글"), "위\n아래 글")
        self.assertEqual(subs.plain_text("{\\p1}m 0 0 l 10 10{\\p0}"), "")

    def test_burn_filter(self):
        self.assertEqual(
            subs.burn_filter("subs_0.ass", 1236, Fraction(30)),
            "settb=1/1000000,setpts=PTS+41200500,subtitles=filename=subs_0.ass,"
            "setpts=PTS-41200500,settb=1/30")
        ntsc = subs.burn_filter("subs_0.ass", 30, Fraction(30000, 1001), "fonts")
        self.assertIn("setpts=PTS+1001500,subtitles=filename=subs_0.ass:fontsdir=fonts,", ntsc)
        self.assertTrue(ntsc.endswith("settb=1001/30000"))
        with self.assertRaises(ValueError):
            subs.burn_filter("it's.ass", 0, Fraction(30))


if __name__ == "__main__":
    unittest.main()
