"""Streaming transcription: no text may get lost between two inferences."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

from transcriber import SAMPLE_RATE, StreamSession, Transcriber


def seg(text, end, probability, start=0.0):
    return SimpleNamespace(text=text, start=start, end=end,
                           words=[SimpleNamespace(probability=probability)])


def pcm(seconds):
    return b"\1\0" * int(seconds * SAMPLE_RATE)


def sound(*parts):
    """Audio from (seconds, volume) parts."""
    rng = np.random.RandomState(0)
    return b"".join((rng.randn(int(s * SAMPLE_RATE)) * volume).astype(np.int16).tobytes()
                    for s, volume in parts)


class FakeModel:
    """Returns the prepared segments, one list per inference."""

    def __init__(self, *results, on_call=None, speech_sec=10.0):
        self.results, self.calls, self.on_call = list(results), 0, on_call
        self.info = SimpleNamespace(duration_after_vad=speech_sec)

    def transcribe(self, *_args, **kwargs):
        self.calls += 1
        self.kwargs = kwargs
        result = self.results.pop(0) if self.results else []
        if self.on_call:
            self.on_call()
        return iter(result), self.info


class ConfirmedSegmentsTest(unittest.TestCase):
    def run_once(self, *segments, audio=None, is_final=False, speech_sec=10.0):
        """Transcribe 5 s of audio. Quiet from the start, so cuts are exact to 0.03 s."""
        t = Transcriber()
        t._model = self.model = FakeModel(list(segments), speech_sec=speech_sec)
        final, partial, cut = t._transcribe_audio(audio or pcm(5.0), is_final)
        return final, partial, max(0.0, round(cut / (2 * SAMPLE_RATE) - 0.03, 2))

    def test_bug1_uncertain_before_certain_is_not_lost(self):
        final, partial, cut = self.run_once(
            seg(" Das ist wichtig.", 4.45, 0.8), seg(" Ja.", 4.9, 0.99))
        self.assertEqual((final, partial, cut), ("", " Das ist wichtig. Ja.", 0.0))

    def test_certain_before_uncertain_is_final(self):
        final, partial, cut = self.run_once(
            seg(" Hallo.", 4.3, 0.99), seg(" Wie geht", 4.9, 0.5, start=4.6))
        self.assertEqual((final, partial, cut), (" Hallo.", " Wie geht", 4.3))

    def test_unfinished_sentence_is_not_final_even_if_certain(self):
        """Would be typed as "ob... ...ob" with the Large Turbo model."""
        for text in (" Ich prüfe, ob...", " Ich prüfe, ob…", " Ich prüfe, ob", " Ich prüfe,"):
            with self.subTest(text=text):
                self.assertEqual(self.run_once(seg(text, 4.6, 0.99)), ("", text, 0.0))
        self.assertEqual(self.run_once(seg(" Fertig?", 4.6, 0.99)), (" Fertig?", "", 4.6))

    def test_certain_sentence_needs_a_short_pause(self):
        """Would be typed as "Wasser. Wasser, Traubenzucker" otherwise."""
        self.assertEqual(self.run_once(seg(" Wasser.", 4.9, 0.99)), ("", " Wasser.", 0.0))

    def test_trailing_silence_confirms(self):
        final, partial, cut = self.run_once(seg(" A.", 1.0, 0.4), seg(" B.", 4.2, 0.4))
        self.assertEqual((final, partial, cut), (" A. B.", "", 4.2))

    def test_end_of_recording_takes_everything(self):
        final, partial, _ = self.run_once(
            seg(" A.", 4.45, 0.4), seg(" B.", 4.9, 0.99), is_final=True)
        self.assertEqual((final, partial), (" A. B.", ""))


    # ── Cutting in the pause ────────────────────────────────────────

    def test_rest_of_the_last_word_does_not_stay_in_the_buffer(self):
        """The word ends at 3.4 s, but the model reports 3.0 s."""
        audio = sound((3.4, 3000), (1.6, 10))
        _, _, cut = self.run_once(seg(" Modell?", 3.0, 0.9), audio=audio)
        self.assertGreaterEqual(cut, 3.35)
        self.assertLess(cut, 3.5)

    def test_gap_inside_the_last_word_is_no_pause(self):
        """As in "schicken": the model reports the end of the word before the "ck"."""
        audio = sound((3.05, 3000), (0.1, 10), (0.25, 1500), (1.6, 10))
        _, _, cut = self.run_once(seg(" schicken?", 3.0, 0.9), audio=audio)
        self.assertGreaterEqual(cut, 3.35)
        self.assertLess(cut, 3.5)

    def test_beginning_of_the_next_word_stays(self):
        """The next word starts at 3.3 s and has a gap (as before a "t") at 3.4 s."""
        audio = sound((3.0, 3000), (0.3, 30), (0.1, 3000), (0.1, 20), (1.5, 3000))
        for following in ([], [seg(" Tag", 5.0, 0.5, start=3.3)]):
            with self.subTest(following=len(following)):
                _, _, cut = self.run_once(seg(" Modell?", 3.0, 0.9), *following, audio=audio)
                self.assertGreater(cut, 2.95)
                self.assertLess(cut, 3.3)

    def test_guessed_end_of_a_sentence_is_not_final(self):
        """"noch [pause] mal schi…": the model already writes "schicken?" and places
        it in the pause. Would be typed as "mal schicken? Mal schicken."."""
        segments = (seg(" Hallo.", 1.0, 0.99), seg(" Kannst du das schicken?", 3.5, 0.9, start=1.6))
        with mock.patch.object(Transcriber, "_has_speech_after", return_value=True) as check:
            self.assertEqual(self.run_once(*segments),
                             (" Hallo.", " Kannst du das schicken?", 1.0))
            self.assertAlmostEqual(check.call_args.args[1], 3.53, places=2)
            # Nobody has to wait forever because of a television in the background
            self.assertEqual(self.run_once(seg(" Hallo.", 2.9, 0.9))[0], " Hallo.")

    def test_only_the_audio_after_the_sentence_is_checked_for_speech(self):
        audio = sound((3.0, 3000), (1.0, 0))
        with mock.patch("transcriber.get_speech_timestamps", return_value=[]) as vad:
            self.assertFalse(Transcriber._has_speech_after(audio, 3.0))
            samples = vad.call_args.args[0]
            self.assertEqual((len(samples), abs(samples).max()), (SAMPLE_RATE, 0.0))
            vad.return_value = [{"start": 0, "end": 4000}]
            self.assertTrue(Transcriber._has_speech_after(audio, 2.0))
            self.assertLess(abs(vad.call_args.args[0]).max(), 1.0)

    # ── Made-up text ────────────────────────────────────────────────

    def test_reported_repetition_is_not_typed(self):
        text = " Der Zug nach Luzern fährt heute leider erst eine halbe Stunde später."
        for is_final in (False, True):
            with self.subTest(is_final=is_final):
                final, partial, cut = self.run_once(
                    seg(text, 0.5, 0.99), is_final=is_final, speech_sec=0.464)
                self.assertEqual((final, partial), ("", ""))
                self.assertGreater(cut, 0.4)      # its audio is gone, too

    def test_invented_segment_does_not_take_others_with_it(self):
        segments = (seg(" Hallo.", 1.0, 0.9), seg(" Untertitelung des ZDF, 2020", 2.0, 0.9),
                    seg(" Tschau.", 3.0, 0.9))
        for is_final in (False, True):
            self.assertEqual(self.run_once(*segments, is_final=is_final)[:2],
                             (" Hallo. Tschau.", ""))

    def test_sentence_said_twice_is_typed_twice(self):
        text = " Ich glaube, das funktioniert."
        self.assertEqual(self.run_once(seg(text, 1.5, 0.99), seg(text, 3.5, 0.99))[0], text * 2)

    def test_previous_text_is_not_given_to_the_model(self):
        """Otherwise the model repeats it as soon as there is hardly any audio."""
        self.run_once(seg(" Hallo.", 1.0, 0.99))
        self.assertIsNone(self.model.kwargs.get("initial_prompt"))
        self.assertIs(self.model.kwargs["condition_on_previous_text"], False)


class StreamTest(unittest.TestCase):
    def stream(self, model, script):
        """Run transcribe_stream while *script(queue, session)* controls it."""
        texts, statuses = [], []

        async def main():
            t = Transcriber(on_final=texts.append, on_status=statuses.append)
            t._model = model
            queue, session = asyncio.Queue(), StreamSession()
            task = asyncio.create_task(t.transcribe_stream(queue, session))
            await script(queue, session)
            await asyncio.wait_for(task, 5)

        asyncio.run(main())
        self.assertEqual(statuses[-1], "idle")
        return "".join(texts)

    def test_stop_transcribes_the_rest(self):
        async def script(queue, session):
            queue.put_nowait(pcm(0.5))
            await asyncio.sleep(0.05)
            session.stop()
        self.assertEqual(self.stream(FakeModel([seg(" Rest", 0.4, 0.3)]), script), " Rest")

    def test_stop_before_the_loop_starts_does_not_hang(self):
        async def script(queue, session):
            queue.put_nowait(pcm(0.5))
            session.stop()
        self.assertEqual(self.stream(FakeModel([seg(" Kurz", 0.4, 0.3)]), script), " Kurz")

    def test_discard_emits_nothing(self):
        model = FakeModel([seg(" Vielen Dank.", 0.4, 0.99)])

        async def script(queue, session):
            queue.put_nowait(pcm(0.5))
            await asyncio.sleep(0.05)
            session.discard()
        self.assertEqual(self.stream(model, script), "")
        self.assertEqual(model.calls, 0)

    def test_discard_during_inference_emits_nothing(self):
        holder = {}
        model = FakeModel([seg(" Zu spät.", 1.0, 0.99)], on_call=lambda: holder["s"].discard())

        async def script(queue, session):
            holder["s"] = session
            queue.put_nowait(pcm(1.2))
        self.assertEqual(self.stream(model, script), "")
        self.assertEqual(model.calls, 1)


if __name__ == "__main__":
    unittest.main()
