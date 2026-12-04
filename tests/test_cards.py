#!/usr/bin/env python3
"""Which card a sample goes to, and the panel's card list (tools/cards.py).

Cards are temporary folders standing in for drive roots, so nothing here
touches a real card.

Run: python -m unittest tests.test_cards -v
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import cards     # noqa: E402
import volumes   # noqa: E402


class CardsCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="spottytube-cards-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.settings = self.root / "settings.json"
        patch = mock.patch.dict(os.environ, {"SPOTTYTUBE_SETTINGS": str(self.settings)})
        patch.start()
        self.addCleanup(patch.stop)

    def card(self, name, sk=True):
        path = self.root / name
        path.mkdir()
        if sk:
            (path / "SK").mkdir()
        return path


class TestPick(CardsCase):
    def test_the_only_set_up_card_is_used(self):
        blank, card = self.card("E", sk=False), self.card("F")
        self.assertEqual(cards.pick([blank, card], ""), card)

    def test_no_set_up_card_means_none(self):
        self.assertIsNone(cards.pick([self.card("E", sk=False)], ""))

    def test_several_and_none_chosen_means_none(self):
        # Writing to the wrong card is worse than asking.
        roots = [self.card("E"), self.card("F")]
        self.assertIsNone(cards.pick(roots, ""))
        self.assertEqual(cards.several(roots, ""), roots)

    def test_the_chosen_card_wins_among_several(self):
        e, f = self.card("E"), self.card("F")
        self.assertEqual(cards.pick([e, f], str(f)), f)
        self.assertEqual(cards.several([e, f], str(f)), [])

    def test_a_chosen_card_that_is_out_falls_back_to_the_only_one(self):
        e = self.card("E")
        self.assertEqual(cards.pick([e], str(self.root / "gone")), e)

    def test_a_chosen_card_without_sk_is_not_used(self):
        e, blank = self.card("E"), self.card("F", sk=False)
        self.assertEqual(cards.pick([e, blank], str(blank)), e)

    def test_paths_compare_as_the_system_does(self):
        e = self.card("E")
        spelled = str(e) + os.sep
        if os.name == "nt":
            spelled = spelled.upper()
        self.assertEqual(cards.pick([e, self.card("F")], spelled), e)

    def test_the_choice_comes_from_the_settings_file(self):
        e, f = self.card("E"), self.card("F")
        self.settings.write_text(json.dumps({"card_root": str(f)}))
        self.assertEqual(cards.pick([e, f]), f)


class TestListing(CardsCase):
    def test_rows_say_what_each_card_is(self):
        e, blank = self.card("E"), self.card("F", sk=False)
        listing = cards.listing([e, blank], "")
        self.assertEqual(listing["using"], str(e))
        rows = {Path(row["root"]).name: row for row in listing["cards"]}
        self.assertTrue(rows["E"]["sk"] and rows["E"]["in_use"])
        self.assertFalse(rows["F"]["sk"] or rows["F"]["in_use"])
        self.assertTrue(rows["F"]["writable"])
        self.assertGreater(rows["E"]["size_bytes"], 0)

    @unittest.skipIf(os.name == "nt", "Windows lists removable drives only")
    def test_a_system_mount_with_nothing_to_offer_is_left_out(self):
        efi = self.card("efi", sk=False)
        with mock.patch.object(volumes, "space", return_value=(0, False)):
            self.assertEqual(cards.listing([efi], "")["cards"], [])

    def test_a_locked_card_with_sk_is_listed(self):
        e = self.card("E")
        with mock.patch.object(volumes, "space", return_value=(0, False)):
            row = cards.listing([e], "")["cards"][0]
        self.assertFalse(row["writable"])


class TestChoosing(CardsCase):
    def test_match_accepts_only_a_listed_card(self):
        e = self.card("E")
        self.assertEqual(cards.match(str(e) + os.sep, [e]), e)
        self.assertIsNone(cards.match(str(self.root / "elsewhere"), [e]))

    def test_remember_stores_the_choice_and_keeps_other_settings(self):
        self.settings.write_text(json.dumps({"default_tape": "G"}))
        e = self.card("E")
        cards.remember(e)
        stored = json.loads(self.settings.read_text())
        self.assertEqual(stored["card_root"], str(e))
        self.assertEqual(stored["default_tape"], "G")
        self.assertEqual(cards.chosen(), str(e))

    def test_set_up_creates_only_the_sk_folder(self):
        blank = self.card("E", sk=False)
        cards.set_up(blank)
        self.assertEqual([p.name for p in blank.iterdir()], ["SK"])
        self.assertEqual(list((blank / "SK").iterdir()), [])
        cards.set_up(blank)          # again: no error, nothing more


class TestLabel(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Windows asks the volume")
    def test_linux_names_the_card_after_its_mount_point(self):
        self.assertEqual(volumes.label(Path("/media/you/SPOTYKACH")), "SPOTYKACH")

    @unittest.skipUnless(os.name == "nt", "the volume API is Windows")
    def test_windows_reads_the_label_of_the_system_drive(self):
        system = Path(os.environ.get("SystemDrive", "C:") + "\\")
        self.assertIsInstance(volumes.label(system), str)


if __name__ == "__main__":
    unittest.main(verbosity=2)
