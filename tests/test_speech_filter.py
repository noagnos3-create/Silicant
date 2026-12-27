"""Made-up text is dropped, real speech never. Values are from real measurements."""

import unittest
from types import SimpleNamespace

import speech_filter


def segment(text, *probabilities):
    return SimpleNamespace(text=text, words=[SimpleNamespace(probability=p) for p in probabilities])


class InventedTest(unittest.TestCase):
    def test_model_does_not_believe_itself(self):
        self.assertTrue(speech_filter.is_invented(
            segment(" Der Zug fährt heute später.", 0.1, 0.05, 0.02, 0.2, 0.07)))

    def test_unclear_real_speech_stays(self):
        for text, probability in ((" Ok.", 0.32), (" Nein.", 0.49), (" Genau.", 0.41)):
            with self.subTest(text=text):
                self.assertFalse(speech_filter.is_invented(segment(text, probability)))

    def test_subtitle_credits(self):
        for text in (
            " Untertitelung des ZDF, 2020", " Untertitelung des ZDF für funk, 2017",
            " Untertitel im Auftrag des ZDF für funk, 2017", " Untertitelung. BR 2018",
            " Untertitel der Amara.org-Community", " Copyright WDR 2021", " SWR 2020",
            " Subtitles by the Amara.org community", " Sous-titrage Société Radio-Canada",
            " Sous-titres réalisés par la communauté d'Amara.org",
            " Sottotitoli creati dalla comunità Amara.org",
            " Subtítulos realizados por la comunidad de Amara.org",
            " Legendas pela comunidade Amara.org",
            " Ondertitels ingediend door de Amara.org gemeenschap",
            " Napisy stworzone przez społeczność Amara.org",
        ):
            with self.subTest(text=text):
                self.assertTrue(speech_filter.is_invented(segment(text, 0.95)))

    def test_normal_sentences_about_subtitles_stay(self):
        for text in (
            " Die Untertitel des ZDF sind gut lesbar.", " Untertitel des ZDF finde ich gut.",
            " Untertitelung ist wichtig.", " Das ZDF hat 2020 darüber berichtet.",
            " Kannst du die Untertitel einschalten?", " Vielen Dank für deine Hilfe.",
        ):
            with self.subTest(text=text):
                self.assertFalse(speech_filter.is_invented(segment(text, 0.95)))

    def test_typical_phrases_only_if_clearly_heard(self):
        for text in (" Vielen Dank.", " Vielen Dank fürs Zuschauen!", " Thank you."):
            with self.subTest(text=text):
                self.assertTrue(speech_filter.is_invented(segment(text, 0.55, 0.65)))
                self.assertFalse(speech_filter.is_invented(segment(text, 0.95, 0.99)))

    def test_segment_without_words(self):
        self.assertFalse(speech_filter.is_invented(segment(" Hallo.")))


class TooFastTest(unittest.TestCase):
    def test_reported_repetition(self):
        """16 words "heard" in the last 0.46 s of the previous sentence."""
        text = " Der Zug nach Luzern fährt heute leider erst eine halbe Stunde später als sonst ab."
        self.assertTrue(speech_filter.too_fast([segment(text)], 0.464))
        self.assertFalse(speech_filter.too_fast([segment(text)], 5.3))

    def test_very_fast_speaker(self):
        self.assertFalse(speech_filter.too_fast(
            [segment(" Kannst du mir bitte die"), segment(" Datei nochmal schicken?")], 1.6))

    def test_short_word(self):
        self.assertFalse(speech_filter.too_fast([segment(" Ja.")], 0.45))


if __name__ == "__main__":
    unittest.main()
