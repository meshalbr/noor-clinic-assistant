"""Thread-safe counters and summaries rendered as Prometheus text format."""
from __future__ import annotations

import re
import threading

_NAME_RE = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*\Z")
_LABEL_KEY_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*\Z")


def _check_name(name: str) -> None:
    if not isinstance(name, str) or _NAME_RE.match(name) is None:
        raise ValueError(f"invalid metric name: {name!r}")


def _normalize_labels(labels: dict[str, str] | None) -> tuple[tuple[str, str], ...]:
    if not labels:
        return ()
    items = []
    for key, value in labels.items():
        if not isinstance(key, str) or _LABEL_KEY_RE.match(key) is None:
            raise ValueError(f"invalid label key: {key!r}")
        items.append((key, str(value)))
    return tuple(sorted(items))


def _format_labels(items: tuple[tuple[str, str], ...]) -> str:
    if not items:
        return ""
    parts = [f'{key}="{_escape_value(value)}"' for key, value in items]
    return "{" + ",".join(parts) + "}"


def _escape_value(value: str) -> str:
    return (
        value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    )


def _format_number(value: float) -> str:
    number = float(value)
    if number.is_integer() and abs(number) < 1e16:
        return str(int(number))
    return repr(number)


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._types: dict[str, str] = {}
        self._counters: dict[str, dict[tuple[tuple[str, str], ...], float]] = {}
        self._summaries: dict[str, dict[tuple[tuple[str, str], ...], list[float]]] = {}

    def inc(self, name: str, labels: dict[str, str] | None = None, value: float = 1.0) -> None:
        _check_name(name)
        key = _normalize_labels(labels)
        with self._lock:
            kind = self._types.setdefault(name, "counter")
            if kind != "counter":
                raise ValueError(f"metric {name!r} is a summary")
            samples = self._counters.setdefault(name, {})
            samples[key] = samples.get(key, 0.0) + float(value)

    def observe(self, name: str, seconds: float, labels: dict[str, str] | None = None) -> None:
        _check_name(name)
        key = _normalize_labels(labels)
        with self._lock:
            kind = self._types.setdefault(name, "summary")
            if kind != "summary":
                raise ValueError(f"metric {name!r} is a counter")
            samples = self._summaries.setdefault(name, {})
            entry = samples.setdefault(key, [0, 0.0])
            entry[0] += 1
            entry[1] += float(seconds)

    def get(self, name: str, labels: dict[str, str] | None = None) -> float:
        _check_name(name)
        key = _normalize_labels(labels)
        with self._lock:
            kind = self._types.get(name)
            if kind == "counter":
                return float(self._counters.get(name, {}).get(key, 0.0))
            if kind == "summary":
                entry = self._summaries.get(name, {}).get(key)
                return float(entry[0]) if entry else 0.0
            return 0.0

    def render(self) -> str:
        with self._lock:
            names = sorted(self._types)
            lines: list[str] = []
            for name in names:
                kind = self._types[name]
                lines.append(f"# TYPE {name} {kind}\n")
                if kind == "counter":
                    samples = self._counters.get(name, {})
                    for key in sorted(samples, key=_format_labels):
                        lines.append(f"{name}{_format_labels(key)} {_format_number(samples[key])}\n")
                else:
                    samples = self._summaries.get(name, {})
                    for key in sorted(samples, key=_format_labels):
                        count, total = samples[key]
                        lines.append(f"{name}_count{_format_labels(key)} {_format_number(count)}\n")
                        lines.append(f"{name}_sum{_format_labels(key)} {_format_number(total)}\n")
            return "".join(lines)

    def reset(self) -> None:
        with self._lock:
            self._types.clear()
            self._counters.clear()
            self._summaries.clear()


METRICS = Metrics()
