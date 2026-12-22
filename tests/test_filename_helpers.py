import unittest

from oopz_tts.filenames import MAX_STEM_UNITS, allocate_filename, match_filename, safe_stem


def utf16_units(value):
    return len(value.encode("utf-16-le")) // 2


class FilenameHelpersTests(unittest.TestCase):
    def test_chinese_titles_and_invalid_windows_characters(self):
        self.assertEqual(safe_stem('  你好<朋友>:"/\\|?*\x00\n . '), '你好＜朋友＞：＂／＼｜？＊')
        self.assertEqual(safe_stem("测试？"), "测试？")
        self.assertEqual(safe_stem(".."), "音效")
        self.assertEqual(safe_stem("\x00\x1f"), "音效")

    def test_devices_are_safe_even_before_an_extension(self):
        for name in ("con", "PRN.txt", "AUX", "NUL.tar.gz", "COM1", "LPT9", "COM¹.wav", "LPT²", "COM³", "CON .test", "CONIN$", "CONOUT$"):
            with self.subTest(name=name):
                self.assertTrue(safe_stem(name).startswith("_"))
        self.assertEqual(safe_stem("COM10"), "COM10")

    def test_unicode_limit_leaves_room_for_extension_and_collision_suffix(self):
        title = "😀" * 80
        stem = safe_stem(title)
        self.assertEqual(utf16_units(stem), MAX_STEM_UNITS)
        reserved = set()
        first = allocate_filename(title, ".mp3", reserved)
        second = allocate_filename(title, ".mp3", reserved)
        self.assertNotEqual(first, second)
        self.assertTrue(second.endswith(" (2).mp3"))
        self.assertLessEqual(utf16_units(second[:-4]), MAX_STEM_UNITS)
        self.assertEqual(safe_stem("a\ud800b"), "ab")

    def test_casefold_collision_and_existing_numbered_files(self):
        reserved = {"hello.mp3", "hello (2).mp3"}
        self.assertEqual(allocate_filename("HELLO", ".MP3", reserved), "HELLO (3).mp3")
        self.assertIn("hello (3).mp3", reserved)
        self.assertEqual(allocate_filename("HELLO", ".wav", reserved), "HELLO.wav")

    def test_matching_extension_is_not_duplicated(self):
        reserved = set()
        self.assertEqual(allocate_filename("我的声音.MP3", ".mp3", reserved), "我的声音.mp3")
        self.assertEqual(allocate_filename("我的声音", ".mp3", reserved), "我的声音 (2).mp3")
        with self.assertRaises(ValueError):
            allocate_filename("视频", ".mp4", reserved)

    def test_match_keeps_existing_counter_and_updates_case(self):
        self.assertEqual(match_filename("HELLO", ".mp3", "hello.mp3"), "HELLO.mp3")
        for number in (2, 10, 100):
            with self.subTest(number=number):
                self.assertEqual(match_filename("HELLO", ".mp3", f"hello ({number}).MP3"), f"HELLO ({number}).mp3")
        for basename in ("hello (1).mp3", "hello (02).mp3", "other (2).mp3", "hello (2).wav"):
            self.assertIsNone(match_filename("HELLO", ".mp3", basename))

    def test_match_uses_the_allocator_utf16_truncation_for_numbered_names(self):
        old_title = "a" + "😀" * 80
        new_title = "A" + "😀" * 80
        reserved = set()
        allocated = [allocate_filename(old_title, ".wav", reserved) for _ in range(100)]
        for index in (1, 9, 99):
            basename = allocated[index]
            expected = "A" + basename[1:]
            self.assertEqual(match_filename(new_title, ".wav", basename), expected)
            self.assertLessEqual(utf16_units(expected[:-4]), MAX_STEM_UNITS)


if __name__ == "__main__":
    unittest.main()
