"""Plain-text tables with optional color. Color appears only in a real terminal."""

import os
import shutil
import sys

CODES = {"bold": "1", "dim": "2", "green": "32", "cyan": "36"}


def style(text, *names):
    if (
        not names
        or not sys.stdout.isatty()
        or "NO_COLOR" in os.environ
        or os.environ.get("TERM") == "dumb"
    ):
        return text
    return f"\033[{';'.join(CODES[name] for name in names)}m{text}\033[0m"


def heading(title, subtitle=""):
    print(f"\n{style(title, 'bold')}" + (f"  {style(subtitle, 'dim')}" if subtitle else ""))


def print_hints(hints):
    """Highlight the key to press, which is always the first word."""
    parts = []
    for hint in hints:
        key, _, rest = hint.partition(" ")
        parts.append(f"{style(key, 'cyan')} {style(rest, 'dim')}")
    print("\n" + style("  ·  ", "dim").join(parts))


def print_table(headers, rows, shrinkable):
    """Each cell is (text, *styles). Shorten the shrinkable columns, in order, until it all fits."""
    widths = [max(len(h), *(len(r[i][0]) for r in rows)) for i, h in enumerate(headers)]
    room = max(40, shutil.get_terminal_size().columns) - 2 - 2 * len(headers)
    for index in shrinkable:
        excess = sum(widths) - room
        if excess > 0:
            widths[index] = max(min(widths[index], 10), widths[index] - excess)

    def line(cells):
        out = []
        for index, ((text, *styles), width) in enumerate(zip(cells, widths)):
            text = text if len(text) <= width else text[: width - 1] + "…"
            # The first column holds row numbers.
            text = text.rjust(width) if index == 0 else text.ljust(width)
            out.append(style(text, *styles))
        return ("  " + "  ".join(out)).rstrip()

    print("\n" + line([(h, "dim") for h in headers]))
    print(style("  " + "  ".join("─" * w for w in widths), "dim"))
    for row in rows:
        print(line(row))
