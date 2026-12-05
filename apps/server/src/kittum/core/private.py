"""Recognising a private value (a key, a password, the contact address) in text or bytes.

`PrivateValues` is the one matcher the gateway's scrub, the recording checks, and the bundle's
seal scan all use. For each value it recognises exactly these spellings:

- each character of the value in either letter case (including multi-character case expansions
  such as `ß` -> `SS`, with each expanded character in either case), written in any of these ways,
  the case and the way chosen independently per character:
  - literally (in bytes, its UTF-8 encoding);
  - as `%XX` for each byte of its UTF-8 encoding, with the hex digits in either case, whether or
    not that character needs encoding;
  - as a JSON `\\uXXXX` escape, hex digits in either case (a surrogate pair outside the BMP);
  - as a JSON backslash escape, for the characters that have one (`\\"`, `\\\\`, `\\/`, `\\b`,
    `\\f`, `\\n`, `\\r`, `\\t`);
  - as `+`, for a space;
- the base64 and the base64url form of the UTF-8 bytes of the value as configured, all in lower
  case, and all in upper case, at each of the three alignments it can take inside a longer base64
  text (only the characters that the value alone decides). These forms are exact: the case of a
  base64 character carries data.

It recognises nothing else: not split by line breaks, not in other encodings or compressed, not
base64 of a value in mixed case. Values without backslashes compile to a backtrack-free regex;
values with backslashes run a bit-parallel NFA, so every search takes time linear in the size of
what is searched, even on adversarial backslash runs.
"""

import base64
import itertools
import re
from collections import defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

_JSON_ESCAPES = {'"': '\\"', "\\": "\\\\", "/": "\\/", "\b": "\\b", "\f": "\\f", "\n": "\\n"}
_JSON_ESCAPES |= {"\r": "\\r", "\t": "\\t"}

type _Alt[T] = tuple[frozenset[T], ...]


def _hex(byte: int) -> str:
    """A regex for two hex digits of `byte`, letters in either case."""
    return "".join(f"[{d.lower()}{d.upper()}]" if d.isalpha() else d for d in f"{byte:02x}")


def _hex_sets(byte: int) -> tuple[frozenset[str], frozenset[str]]:
    hi, lo = f"{byte:02x}"
    return (
        frozenset({hi, hi.upper()}) if hi.isalpha() else frozenset({hi}),
        frozenset({lo, lo.upper()}) if lo.isalpha() else frozenset({lo}),
    )


def _cases(char: str) -> list[str]:
    """`char` and its other letter cases."""
    return list(dict.fromkeys((char, char.lower(), char.upper())))


def _single_character_forms(char: str) -> list[str]:
    """Regex alternatives for a single-character spelling of `char`."""
    forms = [
        re.escape(char),
        "".join("%" + _hex(b) for b in char.encode()),
    ]
    units = char.encode("utf-16-be")
    forms.append(
        "".join(r"\\u" + _hex(units[i]) + _hex(units[i + 1]) for i in range(0, len(units), 2))
    )
    if char in _JSON_ESCAPES:
        forms.append(re.escape(_JSON_ESCAPES[char]))
    if char == " ":
        forms.append(r"\+")
    return forms


def _character(char: str) -> str:
    """A regex for one character of a value in every per-character spelling, in either case."""
    forms: list[str] = []
    for case in _cases(char):
        if len(case) == 1:
            forms += _single_character_forms(case)
        else:
            forms.append("".join(_character(c) for c in case))
    return "(?:" + "|".join(dict.fromkeys(forms)) + ")"


def _single_char_alts(char: str) -> list[_Alt[str]]:
    """Symbol-set sequences for one 1-character case of `char`."""
    alts: list[_Alt[str]] = [(frozenset({char}),)]
    pct: list[frozenset[str]] = []
    for b in char.encode():
        hi, lo = _hex_sets(b)
        pct += [frozenset({"%"}), hi, lo]
    alts.append(tuple(pct))
    units = char.encode("utf-16-be")
    u_esc: list[frozenset[str]] = []
    for i in range(0, len(units), 2):
        h1, l1 = _hex_sets(units[i])
        h2, l2 = _hex_sets(units[i + 1])
        u_esc += [frozenset({"\\"}), frozenset({"u"}), h1, l1, h2, l2]
    alts.append(tuple(u_esc))
    if char in _JSON_ESCAPES:
        alts.append(tuple(frozenset({c}) for c in _JSON_ESCAPES[char]))
    if char == " ":
        alts.append((frozenset({"+"}),))
    return alts


def _char_alts_str(char: str) -> list[_Alt[str]]:
    """Every per-character spelling of `char` (text symbols)."""
    alts: list[_Alt[str]] = []
    for case in _cases(char):
        if len(case) == 1:
            alts += _single_char_alts(case)
        else:
            parts = [_char_alts_str(c) for c in case]
            for combo in itertools.product(*parts):
                alts.append(tuple(itertools.chain.from_iterable(combo)))
    return list(dict.fromkeys(alts))


def _literal_cases(char: str) -> list[str]:
    """Every literal string spelling of `char` admitted by `_cases`."""
    forms: list[str] = []
    for case in _cases(char):
        if len(case) == 1:
            forms.append(case)
        else:
            for combo in itertools.product(*(_literal_cases(c) for c in case)):
                forms.append("".join(combo))
    return list(dict.fromkeys(forms))


def _is_plain(value: str, matched: str) -> bool:
    """Whether `matched` is a literal per-character case spelling of `value`."""
    positions = {0}
    for char in value:
        alts = _literal_cases(char)
        nxt: set[int] = set()
        for pos in positions:
            for alt in alts:
                if matched.startswith(alt, pos):
                    nxt.add(pos + len(alt))
        if not nxt:
            return False
        positions = nxt
    return len(matched) in positions


def _char_alts_bytes(char: str) -> list[_Alt[int]]:
    """Every per-character spelling of `char` (UTF-8 byte symbols)."""
    alts: list[_Alt[int]] = []
    for alt in _char_alts_str(char):
        byte_steps: list[frozenset[int]] = []
        for s in alt:
            if len(s) == 1:
                (sym,) = s
                byte_steps.extend(frozenset({b}) for b in sym.encode())
            else:
                assert all(len(c.encode()) == 1 for c in s)
                byte_steps.append(frozenset(c.encode()[0] for c in s))
        alts.append(tuple(byte_steps))
    return list(dict.fromkeys(alts))


def _base64_forms(value: str) -> list[str]:
    """The base64 and base64url characters that the bytes of `value`, of it in lower case, and of
    it in upper case alone decide, at each alignment."""
    found: list[str] = []
    for data, offset in itertools.product(
        dict.fromkeys(v.encode() for v in (value, value.lower(), value.upper())), range(3)
    ):
        encoded = base64.b64encode(b"\0" * offset + data).decode().rstrip("=")
        start = -(-offset * 8 // 6)
        end = (offset + len(data)) * 8 // 6
        part = encoded[start:end]
        if part:
            found += [part, part.replace("+", "-").replace("/", "_")]
    return found


def _pattern(value: str) -> str:
    spelled = "".join(_character(c) for c in value)
    forms = sorted(set(_base64_forms(value)), key=len, reverse=True)
    return "|".join([spelled, *(re.escape(f) for f in forms)])


class _CompiledNfa[T: (str, int)]:
    """Bit-parallel NFA over a sequence of per-position symbol-set alternatives."""

    def __init__(self, positions: Sequence[Sequence[_Alt[T]]]) -> None:
        self.length = len(positions)
        self.accept_bit = 1 << self.length
        self.max_len = sum(max(len(a) for a in alts) for alts in positions)
        len1: dict[T, int] = {}
        pipes: dict[tuple[int, int], list[dict[T, int]]] = {}
        for i, alts in enumerate(positions):
            bit = 1 << i
            slot_by_len: defaultdict[int, int] = defaultdict(int)
            for alt in alts:
                d = len(alt)
                if d == 1:
                    for sym in alt[0]:
                        len1[sym] = len1.get(sym, 0) | bit
                else:
                    slot = slot_by_len[d]
                    slot_by_len[d] = slot + 1
                    key = (d, slot)
                    masks = pipes.get(key)
                    if masks is None:
                        masks = [{} for _ in range(d)]
                        pipes[key] = masks
                    for k, syms in enumerate(alt):
                        step_map = masks[k]
                        for sym in syms:
                            step_map[sym] = step_map.get(sym, 0) | bit
        self.len1 = len1
        self.pipelines: tuple[tuple[int, tuple[dict[T, int], ...]], ...] = tuple(
            (d, tuple(masks)) for (d, _), masks in pipes.items()
        )

    def first_end(
        self, data: Sequence[T], pos: int, skip: Callable[[int], int | None]
    ) -> int | None:
        """Earliest end index (> pos) of any match in `data[pos:]`, or None."""
        n = len(data)
        len1 = self.len1
        pipelines = self.pipelines
        accept_bit = self.accept_bit
        pipe_states = [[0] * (d - 1) for d, _ in pipelines]
        boundary = 0
        has_pipe = False
        i = pos
        while i < n:
            if not boundary and not has_pipe:
                nxt = skip(i)
                if nxt is None:
                    return None
                i = nxt
            boundary |= 1
            sym = data[i]
            next_boundary = (boundary & len1.get(sym, 0)) << 1
            has_pipe = False
            for idx, (d, masks) in enumerate(pipelines):
                state = pipe_states[idx]
                completed = state[d - 2] & masks[d - 1].get(sym, 0)
                if completed:
                    next_boundary |= completed << 1
                for k in range(d - 2, 0, -1):
                    v = state[k - 1] & masks[k].get(sym, 0)
                    state[k] = v
                    if v:
                        has_pipe = True
                v0 = boundary & masks[0].get(sym, 0)
                state[0] = v0
                if v0:
                    has_pipe = True
            boundary = next_boundary
            i += 1
            if boundary & accept_bit:
                return i
        return None

    def leftmost_start(self, data: Sequence[T], lo: int, hi: int) -> int:
        """Smallest index `s` in `[lo, hi)` where a match starts (called on the reversed NFA)."""
        len1 = self.len1
        pipelines = self.pipelines
        accept_bit = self.accept_bit
        pipe_states = [[0] * (d - 1) for d, _ in pipelines]
        boundary = 0
        best = hi
        for i in range(hi - 1, lo - 1, -1):
            boundary |= 1
            sym = data[i]
            next_boundary = (boundary & len1.get(sym, 0)) << 1
            for idx, (d, masks) in enumerate(pipelines):
                state = pipe_states[idx]
                completed = state[d - 2] & masks[d - 1].get(sym, 0)
                if completed:
                    next_boundary |= completed << 1
                for k in range(d - 2, 0, -1):
                    state[k] = state[k - 1] & masks[k].get(sym, 0)
                state[0] = boundary & masks[0].get(sym, 0)
            boundary = next_boundary
            if boundary & accept_bit:
                best = i
        return best

    def longest_end(self, data: Sequence[T], start: int) -> int:
        """Largest end index of a match anchored at `start`."""
        limit = min(len(data), start + self.max_len)
        len1 = self.len1
        pipelines = self.pipelines
        accept_bit = self.accept_bit
        pipe_states = [[0] * (d - 1) for d, _ in pipelines]
        boundary = 1
        best = start
        for i in range(start, limit):
            sym = data[i]
            next_boundary = (boundary & len1.get(sym, 0)) << 1
            has_pipe = False
            for idx, (d, masks) in enumerate(pipelines):
                state = pipe_states[idx]
                completed = state[d - 2] & masks[d - 1].get(sym, 0)
                if completed:
                    next_boundary |= completed << 1
                for k in range(d - 2, 0, -1):
                    v = state[k - 1] & masks[k].get(sym, 0)
                    state[k] = v
                    if v:
                        has_pipe = True
                v0 = boundary & masks[0].get(sym, 0)
                state[0] = v0
                if v0:
                    has_pipe = True
            boundary = next_boundary
            if boundary & accept_bit:
                best = i + 1
            if not boundary and not has_pipe:
                break
        return best


class _ValueNfa:
    """Bit-parallel matcher for one value's per-character spellings (text and bytes)."""

    def __init__(self, index: int, value: str) -> None:
        self.index = index
        self.value = value
        first = _character(value[0])
        self._first_text = re.compile(first)
        self._first_bytes = re.compile(first.encode())
        text_pos = [_char_alts_str(c) for c in value]
        bytes_pos = [_char_alts_bytes(c) for c in value]
        self._fwd_text = _CompiledNfa(text_pos)
        self._rev_text = _CompiledNfa([[a[::-1] for a in alts] for alts in reversed(text_pos)])
        self._fwd_bytes = _CompiledNfa(bytes_pos)
        self._rev_bytes = _CompiledNfa([[a[::-1] for a in alts] for alts in reversed(bytes_pos)])

    def _skip_text(self, data: str) -> Callable[[int], int | None]:
        search = self._first_text.search

        def skip(pos: int) -> int | None:
            m = search(data, pos)
            return None if m is None else m.start()

        return skip

    def _skip_bytes(self, data: bytes) -> Callable[[int], int | None]:
        search = self._first_bytes.search

        def skip(pos: int) -> int | None:
            m = search(data, pos)
            return None if m is None else m.start()

        return skip

    def holds(self, data: str | bytes) -> bool:
        if isinstance(data, str):
            return self._fwd_text.first_end(data, 0, self._skip_text(data)) is not None
        return self._fwd_bytes.first_end(data, 0, self._skip_bytes(data)) is not None

    def search_span(self, data: str | bytes, pos: int = 0) -> tuple[int, int] | None:
        if isinstance(data, str):
            end = self._fwd_text.first_end(data, pos, self._skip_text(data))
            if end is None:
                return None
            lo = max(pos, end - self._fwd_text.max_len)
            hi = min(len(data), end + self._fwd_text.max_len)
            start = self._rev_text.leftmost_start(data, lo, hi)
            return start, self._fwd_text.longest_end(data, start)
        end = self._fwd_bytes.first_end(data, pos, self._skip_bytes(data))
        if end is None:
            return None
        lo = max(pos, end - self._fwd_bytes.max_len)
        hi = min(len(data), end + self._fwd_bytes.max_len)
        start = self._rev_bytes.leftmost_start(data, lo, hi)
        return start, self._fwd_bytes.longest_end(data, start)


class PrivateValues:
    """The private values of a deployment, recognised in each spelling the module names."""

    def __init__(self, values: Iterable[str | None]) -> None:
        # Longest first, so a value that holds another is matched whole.
        self.values: tuple[str, ...] = tuple(
            sorted(dict.fromkeys(v for v in values if v), key=len, reverse=True)
        )
        self._text: re.Pattern[str] | None = None
        self._bytes: re.Pattern[bytes] | None = None
        self._nfas: tuple[_ValueNfa, ...] = ()
        if not self.values:
            return
        regex_parts: list[str] = []
        nfas: list[_ValueNfa] = []
        for i, v in enumerate(self.values):
            if "\\" in v:
                nfas.append(_ValueNfa(i, v))
                forms = sorted(set(_base64_forms(v)), key=len, reverse=True)
                if forms:
                    regex_parts.append(f"(?P<v{i}>{'|'.join(re.escape(f) for f in forms)})")
            else:
                regex_parts.append(f"(?P<v{i}>{_pattern(v)})")
        if regex_parts:
            source = "|".join(regex_parts)
            self._text = re.compile(source)
            self._bytes = re.compile(source.encode())
        self._nfas = tuple(nfas)

    def __bool__(self) -> bool:
        return bool(self.values)

    def find(self, data: str | bytes) -> str | None:
        """The first private value `data` holds, in any recognised spelling, or None."""
        best: tuple[int, int] | None = None  # (start, value_index)
        if isinstance(data, str):
            found = self._text.search(data) if self._text else None
        else:
            found = self._bytes.search(data) if self._bytes else None
        if found is not None:
            assert found.lastgroup is not None
            best = (found.start(), int(found.lastgroup[1:]))
        for nfa in self._nfas:
            span = nfa.search_span(data)
            if span is not None:
                cand = (span[0], nfa.index)
                if best is None or cand < best:
                    best = cand
        return None if best is None else self.values[best[1]]

    def holds(self, data: str | bytes) -> bool:
        if isinstance(data, str):
            if self._text and self._text.search(data) is not None:
                return True
        elif self._bytes and self._bytes.search(data) is not None:
            return True
        return any(nfa.holds(data) for nfa in self._nfas)

    def replace(self, text: str, stand_in: Callable[[str, bool], str]) -> str:
        """`text` with each recognised spelling of a value, the whole matched span, replaced by
        `stand_in(value, plain)`, where `plain` says whether it was written literally, in any
        letter case."""
        if not self.values:
            return text
        if not self._nfas:
            assert self._text is not None

            def replaced(found: re.Match[str]) -> str:
                assert found.lastgroup is not None
                value = self.values[int(found.lastgroup[1:])]
                return stand_in(value, _is_plain(value, found.group()))

            return self._text.sub(replaced, text)

        out: list[str] = []
        pos = 0
        n = len(text)
        while pos < n:
            best_start = n + 1
            best_end = -1
            best_idx = -1
            if self._text is not None:
                m = self._text.search(text, pos)
                if m is not None:
                    assert m.lastgroup is not None
                    best_start = m.start()
                    best_end = m.end()
                    best_idx = int(m.lastgroup[1:])
            for nfa in self._nfas:
                span = nfa.search_span(text, pos)
                if span is not None:
                    s, e = span
                    if (
                        s < best_start
                        or (s == best_start and nfa.index < best_idx)
                        or (s == best_start and nfa.index == best_idx and e > best_end)
                    ):
                        best_start, best_end, best_idx = s, e, nfa.index
            if best_idx < 0:
                out.append(text[pos:])
                break
            out.append(text[pos:best_start])
            value = self.values[best_idx]
            out.append(stand_in(value, _is_plain(value, text[best_start:best_end])))
            pos = best_end
        return "".join(out)


__all__ = ["PrivateValues"]
