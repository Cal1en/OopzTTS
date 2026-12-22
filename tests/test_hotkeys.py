import unittest

from oopz_tts.hotkeys import ChordMatcher, format_hotkey, hotkey_identity, key_name, normalize_hotkey


O, P, SHIFT, ONE, TWO = 0x18, 0x19, 0x2A, 0x4F, 0x50


def bind(prefixes=(O,), trigger=ONE):
    return {'prefixes': list(prefixes), 'trigger': trigger}


class PhysicalBindingTests(unittest.TestCase):
    def test_canonicalization_and_names(self):
        self.assertIsNone(normalize_hotkey(None))
        self.assertEqual(normalize_hotkey(bind((P, O, P))), bind((O, P)))
        self.assertEqual(hotkey_identity(bind((P, O))), hotkey_identity(bind((O, P))))
        self.assertEqual(format_hotkey(bind()), 'O + 小键盘1')
        self.assertNotEqual(key_name(ONE), key_name(0x02))
        self.assertNotEqual(key_name(ONE), key_name(0xE04F))
        self.assertNotEqual(key_name(0x1D), key_name(0xE01D))

    def test_malformed_bindings_are_rejected(self):
        values = [False, '', [], {}, {'prefixes': [], 'trigger': ONE}, bind((O,), O),
                  bind((True,)), bind((0,)), bind((-65535,)), bind((0x10000002,)),
                  bind((0xD018,)), bind((0xE000,)), bind((0xE02A,))]
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_hotkey(value)
        self.assertEqual(format_hotkey({'bad': True}), '无效快捷键')


class AnchoredMatcherTests(unittest.TestCase):
    def test_stop_works_while_paused_and_preempts_more_specific_effect(self):
        for enabled in (True, False):
            matcher = ChordMatcher()
            matcher.configure([('specific', bind((O, SHIFT))), (ChordMatcher.STOP, bind())], enabled=enabled)
            matcher.event(1, SHIFT, True)
            matcher.event(1, O, True)
            self.assertEqual(matcher.event(1, ONE, True).action, ChordMatcher.STOP)
            self.assertIsNone(matcher.event(1, ONE, True).action)
            matcher.event(1, ONE, False)
            self.assertEqual(matcher.event(1, ONE, True).action, ChordMatcher.STOP)

    def setUp(self):
        self.matcher = ChordMatcher()
        self.matcher.configure([('one', bind()), ('two', bind(trigger=TWO))])

    def down(self, key, device=1):
        return self.matcher.event(device, key, True)

    def up(self, key, device=1):
        return self.matcher.event(device, key, False)

    def test_prefix_first_required_and_trigger_repeats_do_not_fire(self):
        self.assertIsNone(self.down(ONE).action)
        self.assertIsNone(self.down(O).action)
        self.up(ONE)
        self.assertEqual(self.down(ONE).action, 'one')
        self.assertIsNone(self.down(ONE).action)
        self.up(ONE)
        self.assertEqual(self.down(ONE).action, 'one')

    def test_hold_prefix_for_several_effects_while_wasd_is_held(self):
        for key in (0x11, 0x1E, 0x20, O):
            self.down(key)
        self.assertEqual(self.down(ONE).action, 'one')
        self.up(ONE)
        self.assertEqual(self.down(TWO).action, 'two')
        self.up(TWO)
        self.assertEqual(self.down(ONE).action, 'one')

    def test_usb_numpad_can_be_on_another_device(self):
        self.down(O, 1)
        self.assertEqual(self.down(ONE, 2).action, 'one')
        self.up(ONE, 2)
        self.assertEqual(self.down(TWO, 2).action, 'two')
        self.matcher.remove_device(1)
        self.up(ONE, 2)
        self.assertIsNone(self.down(ONE, 2).action)

    def test_releasing_same_key_on_other_keyboard_does_not_release_prefix(self):
        self.down(O, 1)
        self.down(O, 2)
        self.up(O, 1)
        self.assertEqual(self.down(ONE, 3).action, 'one')

    def test_longest_prefix_wins_and_equal_best_ambiguity_does_not_play(self):
        self.matcher.configure([('one', bind()), ('shifted', bind((O, SHIFT))), ('p', bind((P,)))])
        self.down(O)
        self.down(SHIFT)
        self.assertEqual(self.down(ONE).action, 'shifted')
        self.up(ONE)
        self.up(SHIFT)
        self.down(P)
        result = self.down(ONE)
        self.assertTrue(result.conflict)
        self.assertIsNone(result.action)

    def test_paused_only_matches_resume_binding(self):
        self.matcher.configure([('one', bind()), (ChordMatcher.PAUSE, bind(trigger=0x52))], enabled=False)
        self.down(O)
        self.assertIsNone(self.down(ONE).action)
        self.assertEqual(self.down(0x52).action, ChordMatcher.PAUSE)

    def test_rearm_waits_for_previously_held_binding_keys(self):
        self.down(0x11)  # Unrelated held movement must not block rearming.
        self.down(O)
        self.matcher.rearm()
        self.assertIsNone(self.down(ONE).action)
        self.up(ONE)
        self.up(O)
        self.down(O)
        self.assertEqual(self.down(ONE).action, 'one')

    def test_recording_does_not_play_and_requires_all_keys_to_be_released(self):
        self.matcher.begin_recording()
        self.down(O)
        self.down(P)
        self.assertIsNone(self.down(ONE).action)
        self.assertIsNone(self.up(ONE).recorded)
        self.assertIsNone(self.up(P).recorded)
        self.assertEqual(self.up(O).recorded, bind((O, P)))
        self.matcher.cancel_recording()
        self.down(O)
        self.assertEqual(self.down(ONE).action, 'one')

    def test_recording_ignores_keys_held_before_record_button(self):
        self.down(O)
        self.matcher.begin_recording()
        self.down(ONE)
        self.up(ONE)
        self.assertIsNone(self.up(O).recorded)
        self.down(P)
        self.down(TWO)
        self.up(TWO)
        self.assertEqual(self.up(P).recorded, bind((P,), TWO))

    def test_device_reset_clears_stuck_keys_and_recording_candidate(self):
        self.down(O)
        self.matcher.reset()
        self.assertIsNone(self.down(ONE).action)
        self.matcher.begin_recording()
        self.down(O)
        self.down(TWO)
        self.matcher.reset()
        self.assertIsNone(self.up(O).recorded)

    def test_resume_repeat_makes_wait_for_break_even_after_reconfigure(self):
        self.down(O)
        self.down(ONE)
        self.matcher.reset()
        self.matcher.configure([('one', bind()), ('two', bind(trigger=TWO))])
        self.assertIsNone(self.down(O).action)
        self.assertIsNone(self.down(ONE).action)
        self.up(ONE)
        self.up(O)
        self.down(O)
        self.assertEqual(self.down(ONE).action, 'one')
