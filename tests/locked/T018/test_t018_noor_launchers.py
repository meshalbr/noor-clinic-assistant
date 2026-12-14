"""Locked tests for T018: no laptop-only Python paths; launchers use the project's .venv."""
import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
FILES = ["start.bat", "connect-phone.bat", "connect-sms.bat", "connect-whatsapp.bat",
         "scripts/noor_server.py", "scripts/sms_connect.py", "scripts/phone_connect.py",
         "scripts/whatsapp_connect.py"]


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8-sig")


def py_const(rel, name):
    tree = ast.parse(read(rel))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.unparse(node.value)
    raise AssertionError(f"{name} not found in {rel}")


class TestLaunchers(unittest.TestCase):
    def test_no_laptop_paths_anywhere(self):
        for rel in FILES:
            text = read(rel)
            self.assertNotIn("D:\\envs", text, rel)
            self.assertNotIn("D:\\\\envs", text, rel)

    def test_start_bat(self):
        text = read("start.bat")
        self.assertIn('"%~dp0.venv\\Scripts\\python.exe" -m uvicorn assistant.api.platform:app '
                      "--host 127.0.0.1 --port 8790", text)
        self.assertIn("if not exist .venv\\Scripts\\python.exe (", text)
        self.assertLess(text.index('cd /d "%~dp0"'), text.index("if not exist .venv"))
        self.assertLess(text.index("if not exist .venv"), text.index("-m uvicorn"))

    def test_connect_bats(self):
        for name, script in (("connect-phone.bat", "phone_connect.py"), ("connect-sms.bat", "sms_connect.py"),
                             ("connect-whatsapp.bat", "whatsapp_connect.py")):
            self.assertIn(f'start "" "%~dp0.venv\\Scripts\\pythonw.exe" "%~dp0scripts\\{script}"', read(name), name)

    def test_py_constants(self):
        for rel in ("scripts/noor_server.py", "scripts/sms_connect.py"):
            self.assertEqual(py_const(rel, "PY"), "str(ROOT / '.venv' / 'Scripts' / 'python.exe')", rel)

    def test_docstrings(self):
        for rel in ("scripts/sms_connect.py", "scripts/phone_connect.py", "scripts/whatsapp_connect.py"):
            self.assertIn(".venv\\\\Scripts\\\\pythonw.exe scripts\\\\", read(rel), rel)


if __name__ == "__main__":
    unittest.main()
