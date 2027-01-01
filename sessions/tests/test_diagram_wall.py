"""The shared wall glyph, independent of the diagram layout engines."""

import os
import sys
import unittest
from xml.etree import ElementTree

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sessions
import diagram
import pages


def luminance(colour):
    channels = (int(colour[index:index + 2], 16) / 255 for index in (1, 3, 5))
    linear = (value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in channels)
    return sum(weight * value for weight, value in zip((.2126, .7152, .0722), linear))


class WallIconTest(unittest.TestCase):
    def test_shared_wall_at_both_sizes(self):
        options = {"lang": "d2", "source": "boundary: Company wall", "icons": {"boundary": "wall"}}
        widget = pages.check_widget({"id": "rooms", "kind": "diagram", "title": "Company rooms", "size": "large",
                                     "options": options}, sessions.redact)
        name = widget["options"]["icons"]["boundary"]
        self.assertEqual(name, "wall")
        for size in (16, 24):
            group = ElementTree.fromstring(diagram.safe(diagram._icon(name, 0, 0, size, "currentColor")))
            self.assertIn(f"scale({size / 24:.4f})", group.get("transform"))
            outline = group.find("rect")
            joints = group.find("path")
            self.assertIsNotNone(outline)
            self.assertIsNotNone(joints)
            self.assertEqual(diagram._path_box(joints.get("d")), [float(outline.get(attr)) for attr in ("x", "y", "width", "height")])

    def test_contrast_comes_from_the_painter(self):
        self.assertIn("wall", diagram.ICONS.keys())
        for theme in (diagram.DARK, diagram.LIGHT):
            for stroke, background in (("atext", "atint"), ("info", "infotint"), ("amtext", "amtint"), ("ink3", "card")):
                group = ElementTree.fromstring(diagram._icon("wall", 0, 0, 16, theme[stroke]))
                self.assertEqual(group.get("fill"), "none")
                self.assertEqual(group.get("stroke"), theme[stroke])
                for shape in group.iterfind(".//*"):
                    self.assertLessEqual(set(shape.attrib), {"d", "x", "y", "width", "height", "rx"})
                low, high = sorted((luminance(group.get("stroke")), luminance(theme[background])))
                self.assertGreaterEqual((high + .05) / (low + .05), 4.5)
