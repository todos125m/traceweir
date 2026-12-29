"""Render a completed trace as a text matrix or a standalone DOT document."""

from dataclasses import dataclass

from .codec import Doc, encode
from .lineage import Lineage
from .replay import Replay
from .schedule_check import Schedule


@dataclass(frozen=True)
class Cell:
    wave: int
    step: str
    symbol: str
    detail: str

    def document(self) -> Doc:
        return {
            "wave": self.wave,
            "step": self.step,
            "symbol": self.symbol,
            "detail": self.detail,
        }


class Matrix:
    def __init__(self, trace: Replay):
        self.trace = trace
        self.schedule = Schedule(trace)
        self.cells: dict[tuple[int, str], Cell] = {}
        for i, wave in enumerate(self.schedule.waves, 1):
            for key in wave.selected:
                if key in wave.accepted:
                    symbol, detail = "+", "committed"
                elif key in wave.invalidated:
                    symbol, detail = "~", "retry"
                elif trace.final.status[key] == "blocked":
                    symbol, detail = "-", "blocked"
                else:
                    symbol, detail = "!", "failed"
                self.cells[i, key] = Cell(i, key, symbol, detail)

    def rows(self) -> list[str]:
        keys = list(self.trace.graph.steps)
        labels = max(len(key) for key in keys)
        count = len(self.schedule.waves)
        width = max(2, len(str(count)))
        header = " ".join(f"{i:>{width}}" for i in range(1, count + 1))
        lines = [f"{'step':<{labels}} | {header}"]
        for key in keys:
            row = []
            for wave in range(1, count + 1):
                cell = self.cells.get((wave, key))
                symbol = cell.symbol if cell else "."
                row.append(symbol.rjust(width))
            lines.append(f"{key:<{labels}} | " + " ".join(row))
        return lines

    def render(self) -> str:
        legend = "+ committed   ~ retry   ! failed   - blocked   . idle"
        return "\n".join([*self.rows(), legend])

    def document(self) -> Doc:
        return {
            "run": self.trace.final.run,
            "cells": [c.document() for c in self.cells.values()],
        }


COLORS = {
    "committed": "#bbf7d0",
    "failed": "#fecaca",
    "blocked": "#e2e8f0",
    "pending": "#fef3c7",
}
STYLES = {"control": "dashed", "value": "solid", "overwrite": "dotted"}


def dot(trace: Replay) -> str:
    graph = Lineage(trace)
    rows = [
        "digraph traceweir {",
        "  rankdir=LR;",
        "  node [shape=box,style=filled];",
    ]
    for key in graph.nodes:
        step = trace.graph.steps[key]
        status = trace.final.status.get(key, "pending")
        label = encode(f"{key}\n{step.tool} [{status}]")
        rows.append(
            f'  {encode(key)} [label={label},fillcolor="{COLORS[status]}"];'
        )
    for edge in sorted(graph.edges):
        label = encode(edge.kind + (" " + edge.key if edge.key else ""))
        style = STYLES[edge.kind]
        rows.append(
            f"  {encode(edge.parent)} -> {encode(edge.child)} [label={label},style={style}];"
        )
    rows.append("}")
    return "\n".join(rows)
