"""The broker's image carries every module of broker/ that its code imports.

A module left out of broker/Dockerfile's COPY list passes every test here and
then stops the image at start (ModuleNotFoundError): the image check in CI
only says it exited. This finds it first.

Run: python3 -m unittest discover -s broker/tests -v
"""

import ast
import os
import re
import unittest

BROKER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ImageCarriesItsModules(unittest.TestCase):
    def test_every_imported_module_of_broker_is_copied(self):
        with open(os.path.join(BROKER, "Dockerfile"), encoding="utf-8") as handle:
            copied = {name for line in handle if re.match(r"COPY (?!--)", line) for name in line.split()[1:-1] if name.endswith(".py")}
        own = {name[:-3] for name in os.listdir(BROKER) if name.endswith(".py")}
        needed, todo = set(), ["broker"]
        while todo:
            module = todo.pop()
            if module in needed:
                continue
            needed.add(module)
            with open(os.path.join(BROKER, module + ".py"), encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module] if isinstance(node, ast.ImportFrom) and node.module else []
                todo += [n.split(".")[0] for n in names if n.split(".")[0] in own]
        self.assertEqual(sorted(m + ".py" for m in needed - {m[:-3] for m in copied}), [], "add them to broker/Dockerfile's COPY line")


if __name__ == "__main__":
    unittest.main()
