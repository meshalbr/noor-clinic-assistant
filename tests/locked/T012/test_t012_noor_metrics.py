"""Locked tests for T012: assistant/core/metrics.py."""
import pathlib
import sys
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from assistant.core.metrics import METRICS, Metrics  # noqa: E402


class TestMetrics(unittest.TestCase):
    def test_example_render_exact(self):
        m = Metrics()
        m.inc("noor_http_requests_total", {"status": "200", "method": "GET"})
        m.inc("noor_http_requests_total", {"method": "GET", "status": "200"})
        m.inc("noor_http_requests_total", {"method": "POST", "status": "500"})
        m.observe("noor_llm_seconds", 0.5, {"model": "qwen"})
        m.observe("noor_llm_seconds", 1.25, {"model": "qwen"})
        self.assertEqual(
            m.render(),
            '# TYPE noor_http_requests_total counter\n'
            'noor_http_requests_total{method="GET",status="200"} 2\n'
            'noor_http_requests_total{method="POST",status="500"} 1\n'
            '# TYPE noor_llm_seconds summary\n'
            'noor_llm_seconds_count{model="qwen"} 2\n'
            'noor_llm_seconds_sum{model="qwen"} 1.75\n',
        )

    def test_get_counter_and_summary(self):
        m = Metrics()
        self.assertEqual(m.get("x_total"), 0.0)
        m.inc("x_total", {"a": "1"}, 2.5)
        m.inc("x_total", {"a": "1"})
        self.assertEqual(m.get("x_total", {"a": "1"}), 3.5)
        self.assertEqual(m.get("x_total", {"a": "2"}), 0.0)
        m.observe("t_seconds", 0.2)
        m.observe("t_seconds", 0.3)
        self.assertEqual(m.get("t_seconds"), 2.0)

    def test_no_labels_no_braces_and_float_format(self):
        m = Metrics()
        m.inc("up", value=1)
        m.inc("half_total", value=0.5)
        self.assertEqual(m.render(), "# TYPE half_total counter\nhalf_total 0.5\n# TYPE up counter\nup 1\n")

    def test_label_value_escaping_and_str(self):
        m = Metrics()
        m.inc("e_total", {"path": 'a\\b"c\nd', "code": 404})
        self.assertIn('e_total{code="404",path="a\\\\b\\"c\\nd"} 1\n', m.render())

    def test_bad_names_and_type_clash(self):
        m = Metrics()
        with self.assertRaises(ValueError):
            m.inc("9bad")
        with self.assertRaises(ValueError):
            m.inc("ok_total", {"bad-key": "x"})
        m.inc("c_total")
        with self.assertRaises(ValueError):
            m.observe("c_total", 1.0)
        m.observe("s_seconds", 1.0)
        with self.assertRaises(ValueError):
            m.inc("s_seconds")

    def test_empty_and_reset(self):
        m = Metrics()
        self.assertEqual(m.render(), "")
        m.inc("a_total")
        m.reset()
        self.assertEqual(m.render(), "")
        self.assertEqual(m.get("a_total"), 0.0)

    def test_thread_safe(self):
        m = Metrics()

        def work():
            for _ in range(1000):
                m.inc("hits_total", {"k": "v"})
                m.observe("lat_seconds", 0.001)

        threads = [threading.Thread(target=work) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(m.get("hits_total", {"k": "v"}), 10000.0)
        self.assertEqual(m.get("lat_seconds"), 10000.0)

    def test_shared_instance(self):
        self.assertIsInstance(METRICS, Metrics)


if __name__ == "__main__":
    unittest.main()
