"""Regras puras do jogo de contagem (sem Discord), para poder testar."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

_ROMAN = [
    (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
    (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
    (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
]

_NUMBER_RE = re.compile(r"^[1-9][0-9]*$")
_THREAD_RE = re.compile(r"^\s*contando\s+([IVXLCDM]+)\s*$", re.IGNORECASE)


def to_roman(n: int) -> str:
    if n <= 0:
        raise ValueError("numeral romano precisa ser positivo")
    out = []
    for value, sym in _ROMAN:
        while n >= value:
            out.append(sym)
            n -= value
    return "".join(out)


def from_roman(s: str) -> int | None:
    s = s.upper()
    total, i = 0, 0
    for value, sym in _ROMAN:
        while s.startswith(sym, i):
            total += value
            i += len(sym)
    if i != len(s) or total == 0 or to_roman(total) != s:
        return None  # inválido ou não-canônico (ex.: "IIII")
    return total


def thread_name(game_number: int) -> str:
    return f"contando {to_roman(game_number)}"


def parse_thread_name(name: str) -> int | None:
    m = _THREAD_RE.match(name)
    return from_roman(m.group(1)) if m else None


# Motivos de rejeição
NOT_A_NUMBER = "not_a_number"
WRONG_NUMBER = "wrong_number"
SAME_USER = "same_user"


def check(content: str, author_id: int, count: int, last_user_id: int | None) -> str | None:
    """Retorna None se a mensagem é a próxima contagem válida, senão o motivo."""
    text = content.strip()
    if not _NUMBER_RE.match(text):
        return NOT_A_NUMBER
    if int(text) != count + 1:
        return WRONG_NUMBER
    if last_user_id is not None and author_id == last_user_id:
        return SAME_USER
    return None


@dataclass
class Msg:
    id: int
    author_id: int
    is_bot: bool
    content: str
    created_at: datetime


@dataclass
class Replay:
    count: int = 0
    last_user_id: int | None = None
    last_message_id: int | None = None
    last_at: datetime | None = None
    invalid_ids: list[int] | None = None


def replay(messages: Iterable[Msg], start: Replay | None = None) -> Replay:
    """Reaplica as regras sobre um histórico (do mais antigo ao mais novo)."""
    st = start or Replay()
    invalid = list(st.invalid_ids or [])
    for m in messages:
        if m.is_bot:
            continue
        if check(m.content, m.author_id, st.count, st.last_user_id) is None:
            st.count += 1
            st.last_user_id = m.author_id
            st.last_message_id = m.id
            st.last_at = m.created_at
        else:
            invalid.append(m.id)
    st.invalid_ids = invalid
    return st


def is_palindrome(n: int) -> bool:
    """Palíndromos de 2 ou mais dígitos (11, 22, 101...)."""
    s = str(n)
    return n > 10 and s == s[::-1]


def is_prime(n: int) -> bool:
    if n < 2:
        return False
    if n % 2 == 0:
        return n == 2
    i = 3
    while i * i <= n:
        if n % i == 0:
            return False
        i += 2
    return True


def is_binary(n: int) -> bool:
    """Números escritos só com 0 e 1: 1, 10, 11, 100, 101..."""
    return n > 0 and set(str(n)) <= {"0", "1"}


def sequence_direction(n: int) -> int:
    """+1 para dígitos consecutivos crescentes (123, 1234), -1 para decrescentes
    (321, 4321, 210), 0 caso contrário. Só vale acima de 100 (3+ dígitos)."""
    if n <= 100:
        return 0
    d = [int(c) for c in str(n)]
    steps = {b - a for a, b in zip(d, d[1:])}
    return steps.pop() if steps in ({1}, {-1}) else 0
