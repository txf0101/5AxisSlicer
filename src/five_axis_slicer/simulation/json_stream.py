"""Incremental JSON values with selected arrays converted one item at a time."""
from __future__ import annotations

from collections.abc import Callable
import json
from typing import Any, TextIO, TypeVar

_T = TypeVar("_T")


class JsonStream:
    def __init__(self, stream: TextIO, *, chunk_size: int = 65536) -> None:
        if chunk_size < 1:
            raise ValueError("JSON chunk size must be positive")
        self.stream = stream
        self.chunk_size = chunk_size
        self.buffer = ""
        self.position = 0
        self.eof = False
        self.decoder = json.JSONDecoder()

    def _read_more(self) -> None:
        remaining = self.buffer[self.position:]
        block = self.stream.read(max(self.chunk_size, len(remaining)))
        self.buffer = remaining + block
        self.position = 0
        self.eof = not block

    def peek(self) -> str:
        while True:
            if self.position == len(self.buffer):
                if self.eof:
                    return ""
                self._read_more()
                continue
            char = self.buffer[self.position]
            if char not in " \r\n\t":
                return char
            self.position += 1

    def expect(self, token: str) -> None:
        if self.peek() != token:
            raise ValueError(f"expected JSON delimiter {token!r}")
        self.position += 1

    def value(self) -> Any:
        self.peek()
        while True:
            try:
                result, end = self.decoder.raw_decode(self.buffer, self.position)
            except json.JSONDecodeError:
                if self.eof:
                    raise
                self._read_more()
                continue
            # A number may end at a read boundary or before an incomplete
            # exponent. Wait for its delimiter before accepting the token.
            if end == len(self.buffer) and not self.eof:
                self._read_more()
                continue
            if end < len(self.buffer) and self.buffer[end] not in " \r\n\t,:]}":
                if self.eof:
                    raise ValueError("invalid JSON value delimiter")
                self._read_more()
                continue
            self.position = end
            return result

    def array(self, convert: Callable[[Any], _T]) -> tuple[_T, ...]:
        self.expect("[")
        values: list[_T] = []
        if self.peek() != "]":
            while True:
                values.append(convert(self.value()))
                if self.peek() == "]":
                    break
                self.expect(",")
        self.expect("]")
        return tuple(values)

    def object(self, handlers: dict[str, Callable[[], Any]]) -> dict[str, Any]:
        self.expect("{")
        values: dict[str, Any] = {}
        if self.peek() != "}":
            while True:
                key = self.value()
                if not isinstance(key, str):
                    raise ValueError("JSON object keys must be strings")
                self.expect(":")
                handler = handlers.get(key)
                values[key] = self.value() if handler is None else handler()
                if self.peek() == "}":
                    break
                self.expect(",")
        self.expect("}")
        return values

    def finish(self) -> None:
        if self.peek():
            raise ValueError("extra data after simulation job")
