"""Short Go display with original coordinates. The workspace keeps the exact source."""

from traceweir.codec import Invalid

from . import SingleTask


def numbered_go(path: str, body: str) -> str:
    """Drop visual tabs and empty rows outside possible multiline literals/comments.

    Keep the entire interval from the first through the last raw delimiter verbatim.
    This deliberately overestimates protected ranges, including delimiters that are
    quoted or commented out. No Go parser or code rewrite is involved.
    """
    if not path.endswith(".go"):
        raise Invalid("the gofmt profile requires Go source")
    lines = body.split("\n")
    if lines[-1] == "":
        lines.pop()
    marked = [
        i
        for i, line in enumerate(lines, 1)
        if chr(96) in line or "/*" in line or "*/" in line
    ]
    out = []
    for i, line in enumerate(lines, 1):
        if not marked or i < marked[0] or i > marked[-1]:
            line = line.lstrip("\t")
            if not line:
                continue
        out.append(f"{i} {line}\n")
    return "".join(out)


def go_view(task: SingleTask) -> SingleTask:
    """Return a new, compact view of the original revisions. Host must run gofmt."""
    return SingleTask(
        task.description,
        task.snapshot.with_display(
            numbered_go,
            "Go view: blank rows and indentation may be hidden. Use shown original numbers. "
            "Skip indentation in new Go code except raw data. Host runs gofmt. "
            "Use a short regression test covering boundary behavior.\n",
        ),
    )
