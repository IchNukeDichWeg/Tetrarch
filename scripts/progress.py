#!/usr/bin/env python3
"""progress.py -- how the engine got stronger, version by version.

    python3 scripts/progress.py               # draw docs/progress.svg again
    python3 scripts/progress.py --measure     # every release, 5.5 min, then draw

docs/progress.json holds the numbers. Depth and speed are measured here, on one
machine, from the source of each tag. Elo is not: it is copied by hand from the
confirm match of the release (docs/AB.md), because it takes 10,000 games.

Depth is the deepest iteration that is complete after BUDGET_MS of a search without
a clock. With a clock the older releases ran over their time or left most of it
unused, and that is time management, not search speed.

Speed depends on the machine and on what else runs there, and depth depends on
speed. So a run always measures every release, taking turns position by position.
"""

import argparse
import datetime
import json
import math
import os
import platform
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
DATA = os.path.join(ROOT, "docs", "progress.json")
SVG = os.path.join(ROOT, "docs", "progress.svg")

#: Teams plays its matches at 200 ms a move. FFA uses the same here, so that the
#: two lines can share a panel.
BUDGET_MS = 200
#: The search is stopped after this long. Longer than the budget, or a slow start
#: of the process would cost the last depth.
SEARCH_MS = 450
#: v7 and older refuse FFA.
FFA_SINCE = 8
MODES = ("teams", "ffa")


# --- measuring --------------------------------------------------------------

def positions(mode, count=40):
    """Random legal plies from classic. docs/progress.json holds the result, so
    that a later rule change does not move the positions."""
    from tetrarch import board as B
    from tetrarch import game, movegen
    out = []
    for seed in range(count):
        rng = random.Random(7000 + seed)
        b = B.start_board("classic", B.MODE_FFA if mode == "ffa"
                          else B.MODE_TEAMS)
        for _ in range(8 + 4 * (seed % 5)):
            b.make(rng.choice(movegen.gen_legal(b)))
            if game.resolve(b):
                break
        out.append(b.to_fen4().replace("\n", ""))
    return out


def build(tag, where):
    tree = os.path.join(where, tag)
    os.makedirs(tree)
    tar = subprocess.run(["git", "archive", tag], cwd=ROOT, check=True,
                         stdout=subprocess.PIPE).stdout
    subprocess.run(["tar", "xf", "-", "-C", tree], input=tar, check=True)
    made = subprocess.run(["./setup.sh", "--no-test"], cwd=tree, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if made.returncode:
        raise RuntimeError("%s does not build:\n%s" % (tag, made.stdout))
    return tree


def search(tree, mode, fen4):
    """(depth complete within the budget, nodes, ms) from a fresh process."""
    proc = subprocess.Popen([sys.executable, "uci.py"], cwd=tree, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def send(*lines):
        proc.stdin.write("\n".join(lines) + "\n")
        proc.stdin.flush()

    # The first search of a process pays for loading the library.
    send("setoption name Hash value 16", "setoption name Mode value " + mode,
         "position startpos", "go depth 1")
    for line in proc.stdout:
        if line.startswith("bestmove"):
            break
    # No clock for the engine: it would decide which depths it starts.
    send("position fen4 " + fen4, "go depth 60")
    killer = threading.Timer(SEARCH_MS / 1000, proc.kill)
    killer.start()
    info, stopped = [], False
    for line in proc.stdout:
        words = line.split()
        if words[:2] == ["info", "depth"] and line.endswith("\n"):
            info.append([int(words[words.index(k) + 1])
                         for k in ("depth", "nodes", "time")])
        elif words[:1] == ["bestmove"]:
            stopped = True
            break
    if stopped:
        killer.cancel()
        proc.kill()
    if proc.wait() != -signal.SIGKILL:
        raise RuntimeError("%s ended on its own at %s" % (tree, fen4))
    done = [i[0] for i in info if i[2] <= BUDGET_MS]
    if not done:
        raise RuntimeError("%s: no depth within %d ms" % (tree, BUDGET_MS))
    return max(done), info[-1][1], info[-1][2]


def measure(tags, fens):
    jobs = [(t, m) for t in tags for m in MODES
            if m == "teams" or int(t[1:]) >= FFA_SINCE]
    got = {job: [] for job in jobs}
    where = tempfile.mkdtemp(prefix="tetrarch-progress-")
    try:
        trees = {}
        for n, tag in enumerate(tags, 1):
            print("building %s (%d/%d)" % (tag, n, len(tags)), flush=True)
            trees[tag] = build(tag, where)
        # Position by position through all releases, so that a busy minute hits
        # every one of them and not a single line of the chart.
        count = len(fens["teams"])
        total, done, start = len(jobs) * count, 0, datetime.datetime.now()
        for n in range(count):
            for tag, mode in jobs:
                got[tag, mode].append(search(trees[tag], mode, fens[mode][n]))
                done += 1
                spent = (datetime.datetime.now() - start).total_seconds()
                line = "%d/%d  %d%%  %.0f s, %.0f s left  %s %s   " % (
                    done, total, 100 * done // total, spent,
                    spent / done * (total - done), tag, mode)
                if sys.stdout.isatty():
                    print("\r" + line, end="", flush=True)
                elif done % 50 == 0:
                    print(line, flush=True)
        print()
    finally:
        shutil.rmtree(where)
    return {job: {"depth": round(sum(r[0] for r in rows) / len(rows), 2),
                  "nps": round(1000 * sum(r[1] for r in rows)
                               / sum(r[2] for r in rows))}
            for job, rows in got.items()}


def machine():
    try:
        return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                              capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return platform.processor() or platform.machine()


# --- drawing ----------------------------------------------------------------

SERIES = (("teams", "Teams", "#257de0"), ("ffa", "FFA", "#f47230"))
INK, SOFT, GRID = "#191919", "#666666", "#e6e6e6"
WIDTH, LEFT, RIGHT = 880, 64, 96


def cumulative(versions, mode):
    """[(index, total, error, instrument or None)]. A release without a gain in
    this mode stays level. FFA starts at 0 with the last release before it."""
    out, total, var = [], 0.0, 0.0
    if mode == "ffa":
        first = next(i for i, v in enumerate(versions) if "gain" in v.get(mode, {}))
        out.append((first - 1, 0.0, 0.0, None))
    else:
        first = 0
    for i, v in enumerate(versions[first:], first):
        row = v.get(mode, {})
        if "gain" in row:
            total += row["gain"]
            var += row["err"] ** 2
        out.append((i, total, math.sqrt(var), row.get("instrument")))
    return out


def ticks(top):
    step = 10 ** math.floor(math.log10(top))
    for size in (step / 5, step / 2, step, 2 * step):
        if top / size <= 5:
            break
    return [n * size for n in range(int(math.ceil(top / size)) + 1)]


def panel(y, height, title, note, count, lines, fmt):
    """One panel. `lines` is [(name, colour, [(index, value, error, hollow)])]."""
    top, bottom = y + 44, y + height
    marks = ticks(max(v + e for _n, _c, pts in lines for _i, v, e, _h in pts))

    def px(i):
        return LEFT + (WIDTH - LEFT - RIGHT) * i / (count - 1)

    def py(v):
        return bottom - (bottom - top) * v / marks[-1]

    out = ['<text x="16" y="%d" font-size="15" font-weight="600" fill="%s">%s'
           '</text>' % (y + 14, INK, title),
           '<text x="16" y="%d" font-size="12" fill="%s">%s</text>'
           % (y + 31, SOFT, note)]
    for v in marks:
        out.append('<path d="M%d %.1fH%d" stroke="%s"/>'
                   % (LEFT, py(v), WIDTH - RIGHT, GRID))
        out.append('<text x="%d" y="%.1f" font-size="11" fill="%s" '
                   'text-anchor="end">%s</text>'
                   % (LEFT - 10, py(v) + 4, SOFT, fmt(v)))
    ends = []
    for name, colour, pts in lines:
        band = [(px(i), py(v + e)) for i, v, e, _h in pts] \
            + [(px(i), py(v - e)) for i, v, e, _h in reversed(pts)]
        if any(e for _i, _v, e, _h in pts):
            out.append('<polygon points="%s" fill="%s" opacity="0.15"/>' % (
                " ".join("%.1f,%.1f" % p for p in band), colour))
        out.append('<polyline points="%s" fill="none" stroke="%s" '
                   'stroke-width="2" stroke-linejoin="round" '
                   'stroke-linecap="round"/>' % (
                       " ".join("%.1f,%.1f" % (px(i), py(v))
                                for i, v, _e, _h in pts), colour))
        for i, v, _e, hollow in pts:
            out.append('<circle cx="%.1f" cy="%.1f" r="4" fill="%s" stroke="%s" '
                       'stroke-width="2"/>' % (px(i), py(v),
                                               "#ffffff" if hollow else colour,
                                               colour if hollow else "#ffffff"))
        ends.append([py(pts[-1][1]), name, colour, fmt(pts[-1][1])])
    ends.sort()
    for a, b in zip(ends, ends[1:]):
        b[0] = max(b[0], a[0] + 17)
    for at, name, colour, value in ends:
        x = WIDTH - RIGHT + 12
        out.append('<circle cx="%d" cy="%.1f" r="4" fill="%s"/>' % (x, at, colour))
        out.append('<text x="%d" y="%.1f" font-size="12" fill="%s">%s '
                   '<tspan font-weight="600">%s</tspan></text>'
                   % (x + 9, at + 4, INK, name, value))
    return out, px, bottom


def short(v):
    return ("%.1f" % v).removesuffix(".0")


def draw(data):
    versions = data["versions"]
    n = len(versions)

    def lines(field, scale):
        return [(name, colour, [(i, v[mode][field] / scale, 0, False)
                                for i, v in enumerate(versions)
                                if field in v.get(mode, {})])
                for mode, name, colour in SERIES]

    elo = [(name, colour, [(i, v, e, how == "nodes")
                           for i, v, e, how in cumulative(versions, mode)])
           for mode, name, colour in SERIES]
    where = "%d ms a move on an %s" % (BUDGET_MS, data["machine"])
    body, y = [], 20
    for height, title, note, rows, fmt in (
            (250, "Elo, added up release by release",
             "The gains of the confirm matches. The band is the 95% error. "
             "Hollow points: matches at fixed nodes, not fixed time.",
             elo, lambda v: "%d" % round(v)),
            (190, "Search depth", "Mean over %d positions, %s." % (
                 len(data["positions"]["teams"]), where),
             lines("depth", 1), short),
            (190, "Speed, million nodes per second",
             "Same searches. v6 brought the neural net, which costs more per node "
             "than the hand evaluation did.",
             lines("nps", 1e6), short)):
        part, px, bottom = panel(y, height, title, note, n, rows, fmt)
        body += part
        for i, v in enumerate(versions):
            body.append('<text x="%.1f" y="%d" font-size="11" fill="%s" '
                        'text-anchor="middle">%s</text>'
                        % (px(i), bottom + 18, SOFT, v["tag"]))
        y = bottom + 48
    head = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" '
            'width="%d" height="%d" font-family="system-ui, -apple-system, '
            'Segoe UI, sans-serif" role="img" aria-label="Elo, search depth and '
            'speed of each Tetrarch release">' % (WIDTH, y - 20, WIDTH, y - 20))
    with open(SVG, "w") as fh:
        fh.write("\n".join([head, '<rect width="100%" height="100%" rx="8" '
                            'fill="#ffffff"/>'] + body + ["</svg>"]) + "\n")


def table(data):
    """The same numbers as Markdown, between the markers of docs/PROGRESS.md."""
    out = ["| release | date | mode | gain | total | depth | nodes/s | what |",
           "|---|---|---|---|---|---|---|---|"]
    totals = {m: {i: (t, e) for i, t, e, _h in cumulative(data["versions"], m)}
              for m in MODES}
    for i, v in reversed(list(enumerate(data["versions"]))):
        for mode, name, _colour in SERIES:
            row = v.get(mode)
            if not row:
                continue
            gain = "%+.2f ± %.2f" % (row["gain"], row["err"]) \
                if "gain" in row else "not measured"
            out.append("| %s | %s | %s | %s | %.0f ± %.0f | %s | %s | %s |" % (
                v["tag"], v.get("date", ""), name, gain, *totals[mode][i],
                "%.2f" % row["depth"] if "depth" in row else "",
                "{:,}".format(row["nps"]) if "nps" in row else "",
                row.get("what", "")))
    path = os.path.join(ROOT, "docs", "PROGRESS.md")
    with open(path) as fh:
        text = fh.read()
    begin, end = "<!-- table -->\n", "<!-- end -->"
    a, b = text.index(begin) + len(begin), text.index(end)
    with open(path, "w") as fh:
        fh.write(text[:a] + "\n".join(out) + "\n" + text[b:])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--measure", action="store_true",
                    help="depth and speed of every release in the file")
    args = ap.parse_args()
    with open(DATA) as fh:
        data = json.load(fh)
    if args.measure:
        tags = [v["tag"] for v in data["versions"]]
        for (tag, mode), row in measure(tags, data["positions"]).items():
            data["versions"][tags.index(tag)].setdefault(mode, {}).update(row)
        data["machine"] = machine()
        data["measured"] = datetime.date.today().strftime("%d.%m.%Y")
        with open(DATA, "w") as fh:
            json.dump(data, fh, indent=1)
            fh.write("\n")
    draw(data)
    table(data)
    print("wrote docs/progress.svg and the table in docs/PROGRESS.md")


if __name__ == "__main__":
    main()
