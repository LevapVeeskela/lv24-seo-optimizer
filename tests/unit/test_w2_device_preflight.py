import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from unittest.mock import patch

from lv24_seo.crawl import render_supervisor as rs

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "docs/research/2026-12-15-w2-cpu-only/device-isolation.py.txt"
)
d = SimpleNamespace(**run_path(str(SCRIPT)))


class Tests(unittest.TestCase):
    def setUp(self):
        self.good = sorted(d.EXPECTED)

    def test_valid(self):
        self.assertEqual(d.validate_inventory(json.dumps(self.good[::-1])), self.good)

    def test_unknown(self):
        for name in [
            "unknown device",
            "dxg:",
            "nvidia 0",
            "/dev/dxg",
            "dxg\nname",
            "dxg",
            "dri",
            "card0",
            "nvidia0",
            "kfd",
            "renderD128",
            "gpu0",
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                d.validate_inventory(json.dumps([*self.good, name]))

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            d.validate_inventory(json.dumps([*self.good, "null"]))

    def test_missing(self):
        with self.assertRaises(ValueError):
            d.validate_inventory(json.dumps(self.good[:-1]))

    def test_bad_type(self):
        for x in [None, {}, 1, "null", [*self.good, 1]]:
            with self.subTest(x=x), self.assertRaises(ValueError):
                d.validate_inventory(json.dumps(x))

    def test_bad_json(self):
        for x in ["", "[] trailing", "null\nnull"]:
            with self.subTest(x=x), self.assertRaises(ValueError):
                d.validate_inventory(x)

    def invoke(self, returncode=0, stdout=None, stderr="", error=None):
        result = subprocess.CompletedProcess(
            d.cmd, returncode, json.dumps(self.good) if stdout is None else stdout, stderr
        )
        with (
            patch.object(d.subprocess, "run", return_value=result, side_effect=error) as run,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            ret = d.main()
            run.assert_called_once_with(d.cmd, capture_output=True, text=True, timeout=15)
            return ret

    def test_same_length_duplicate(self):
        with self.assertRaises(ValueError):
            d.validate_inventory(json.dumps([*self.good[:-1], self.good[0]]))

    def test_same_length_accelerator(self):
        with self.assertRaises(ValueError):
            d.validate_inventory(json.dumps([*self.good[:-1], "dxg"]))

    def test_namespace_prefix_matches_supervisor(self):
        argv = rs._argv(Path("fixture"), "https://example.invalid/", "fixture.scope")
        prefix = argv[argv.index("/usr/bin/bwrap") : argv.index("--dir")]
        self.assertEqual(d.cmd[: len(prefix)], prefix)
        self.assertEqual(d.cmd[len(prefix) : len(prefix) + 1], ["--clearenv"])
        self.assertIn("--chdir", d.cmd)

    def test_main_ok(self):
        self.assertEqual(self.invoke(), 0)

    def test_nonzero(self):
        self.assertEqual(self.invoke(returncode=2), 1)

    def test_stderr(self):
        self.assertEqual(self.invoke(stderr="warning"), 1)

    def test_malformed(self):
        self.assertEqual(self.invoke(stdout="bad"), 1)

    def test_timeout(self):
        self.assertEqual(self.invoke(error=subprocess.TimeoutExpired(d.cmd, 15)), 1)

    def test_missing_binary(self):
        self.assertEqual(self.invoke(error=FileNotFoundError()), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
