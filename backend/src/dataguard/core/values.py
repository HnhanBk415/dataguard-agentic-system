"""How the text of a source file is read. Proposed by the server, confirmed by an admin."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, StrictInt

from .base import StrictModel

AmountFormat = Literal["plain", "dot", "comma"]
DateFormat = Literal["iso", "ymd", "dmy", "mdy"]


class ValueRules(StrictModel):
    """Part of a confirmed mapping. The defaults accept only already canonical text."""

    # plain: 250000 · dot: 250.000đ · comma: 250,000 VND
    amount_format: AmountFormat = "plain"
    # iso needs a UTC offset. The others are Vietnam time (+07:00) unless an offset is written.
    date_format: DateFormat = "iso"
    status_map: dict[str, str] = Field(default_factory=dict, max_length=50)
    # Only for a file without a currency column.
    default_currency: Literal["VND"] | None = None
    # Total lines to leave out. The server accepts only rows it recognizes as totals.
    skipped_rows: list[StrictInt] = Field(default_factory=list, max_length=100)


class ValueProposal(StrictModel):
    """None means the file does not settle the question, so a person has to choose."""

    amount_format: AmountFormat | None = None
    date_format: DateFormat | None = None
    status_values: dict[str, str | None] = Field(default_factory=dict)
    needs_default_currency: bool = False
    total_rows: list[StrictInt] = Field(default_factory=list)
