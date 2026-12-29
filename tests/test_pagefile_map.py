import copy
import unittest

from test_pagefile import PAGE, pagefile, store_pages
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)


class MapValidation(unittest.TestCase):
    def test_explicit_null_map_is_rejected(self) -> None:
        data = copy.deepcopy(PAGE)
        data["widgets"][0]["map"] = None

        with self.assertRaisesRegex(pagefile.PageFileError, r"widgets\[0\]\.map:"):
            pagefile.check(data, "overnight")

    def test_omitted_map_is_left_for_the_store(self) -> None:
        data = copy.deepcopy(PAGE)
        del data["widgets"][0]["map"]

        checked = pagefile.check(data, "overnight")

        self.assertNotIn("map", checked["widgets"][0])
        store = store_pages()
        with self.assertRaisesRegex(store.Invalid, "_map_not_valid"):
            store.check_widget(checked["widgets"][0], lambda text: text)

    def test_invalid_select_paths_are_rejected_by_checker_and_store(self) -> None:
        store = store_pages()
        for select in ("   ", "\t", "", ".rows", "rows.", "rows..items", "rows-items", "a" * 61,
                       "a.b.c.d.e.f.g", None, 1):
            with self.subTest(select=select):
                data = copy.deepcopy(PAGE)
                data["widgets"][0]["map"]["select"] = select

                with self.assertRaisesRegex(pagefile.PageFileError, r"widgets\[0\]\.map\.select:"):
                    pagefile.check(data, "overnight")
                with self.assertRaisesRegex(store.Invalid, "_map_select_not_a_path"):
                    store.check_widget(data["widgets"][0], lambda text: text)

    def test_valid_select_paths_are_preserved_by_checker_and_store(self) -> None:
        store = store_pages()
        for select in ("needs_you", "rows.items", "a" * 60, "a.b.c.d.e.f"):
            with self.subTest(select=select):
                data = copy.deepcopy(PAGE)
                data["widgets"][0]["map"]["select"] = select

                checked = pagefile.check(data, "overnight")

                self.assertEqual(checked["widgets"][0]["map"]["select"], select)
                stored = store.check_widget(checked["widgets"][0], lambda text: text)
                self.assertEqual(stored["map"]["select"], select)
