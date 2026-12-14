"""Locked tests for T011: requirements.txt must cover every required import, pinned to exact versions."""
import ast
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
REQ = ROOT / "requirements.txt"
PKG = ROOT / "assistant"

# import name -> distribution name, for imports whose names differ from the package name
IMPORT_TO_DIST = {"yaml": "pyyaml"}

EXPECTED = {
    "cryptography": "51.0.1",
    "fastapi": "0.168.0",
    "httpx": "0.29.0",
    "pydantic": "2.14.4",
    "pytest": "9.2.0",
    "python-multipart": "0.0.34",
    "pyyaml": "6.0.4",
    "uvicorn": "0.56.0",
}


def requirement_lines():
    lines = []
    for raw in REQ.read_text(encoding="utf-8-sig").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            lines.append(line)
    return lines


def pinned():
    out = {}
    for line in requirement_lines():
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)==([0-9][0-9A-Za-z.\-+]*)", line)
        if m:
            out[m.group(1).lower().replace("_", "-")] = m.group(2)
    return out


def required_imports():
    """Third-party modules imported at module level (not inside try/if/def), so always needed."""
    names = set()
    for f in PKG.rglob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        guarded = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Try, ast.If, ast.FunctionDef, ast.AsyncFunctionDef)):
                for child in ast.walk(node):
                    if child is not node:
                        guarded.add(id(child))
        for node in ast.walk(tree):
            if id(node) in guarded:
                continue
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
    return {n for n in names if n not in sys.stdlib_module_names and n != "assistant"}


class TestRequirements(unittest.TestCase):
    def test_every_line_is_pinned_exactly(self):
        lines = requirement_lines()
        self.assertTrue(lines, "requirements.txt has no packages")
        for line in lines:
            self.assertRegex(line, r"^[A-Za-z0-9_.\-]+==[0-9]", f"not pinned with ==: {line!r}")

    def test_every_required_import_is_listed(self):
        listed = set(pinned())
        for module in sorted(required_imports()):
            dist = IMPORT_TO_DIST.get(module, module).lower()
            self.assertIn(dist, listed, f"assistant/ imports {module!r} but requirements.txt lacks {dist!r}")

    def test_exact_versions(self):
        self.assertEqual(pinned(), EXPECTED)

    def test_optional_pypdf_stays_a_comment(self):
        text = REQ.read_text(encoding="utf-8-sig")
        self.assertIn("# pypdf>=4", text)
        self.assertNotIn("pypdf", pinned())


if __name__ == "__main__":
    unittest.main()
