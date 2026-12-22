import ctypes
import unittest

from oopz_tts.hotkeys_win32 import RAWINPUTDEVICE, RAWINPUTHEADER, RAWKEYBOARD, MSG, decode_keyboard


class RawKeyboardDecodeTests(unittest.TestCase):
    def test_numlock_vkey_changes_do_not_change_physical_numpad_identity(self):
        self.assertEqual(decode_keyboard(0x4F, 0, 0x61), (0x4F, True))
        self.assertEqual(decode_keyboard(0x4F, 0, 0x23), (0x4F, True))
        self.assertEqual(decode_keyboard(0x4F, 2, 0x23), (0xE04F, True))
        self.assertEqual(decode_keyboard(0x4F, 1, 0x61), (0x4F, False))

    def test_auxiliary_shifts_overflow_and_unmapped_codes_are_safe(self):
        self.assertIsNone(decode_keyboard(0x2A, 2, 0x10))
        self.assertIsNone(decode_keyboard(0x36, 3, 0x10))
        self.assertEqual(decode_keyboard(0xFF, 0, 0), 'reset')
        self.assertIsNone(decode_keyboard(0x18, 0, 0xFF))
        self.assertIsNone(decode_keyboard(0, 0, 0))

    def test_e1_and_map_virtual_fallback_preserve_extended_codes(self):
        self.assertEqual(decode_keyboard(0x45, 4, 0x13), (0xE145, True))
        self.assertEqual(decode_keyboard(0, 0, 0xA3, lambda _: 0xE01D), (0xE01D, True))

    def test_windows_abi_uses_pointer_sized_headers_and_device_handles(self):
        self.assertEqual(ctypes.sizeof(RAWKEYBOARD), 16)
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(RAWINPUTHEADER), 24)
            self.assertEqual(ctypes.sizeof(RAWINPUTDEVICE), 16)
            self.assertEqual(ctypes.sizeof(MSG), 48)
