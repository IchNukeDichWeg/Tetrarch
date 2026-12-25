#!/usr/bin/env python3
"""threads_probe.py -- what a second search thread does to the first one.

    python3 scripts/threads_probe.py            # 1 min on a Mac, about 2 on Linux

Threads=2 lost at fixed time on an EPYC 7R32 and won on an Apple M5 Pro (docs/AB.md,
"Threads"). This measures the playing thread on the machine at hand: its nodes a
second, the depth it completes, and on Linux where the system put the two threads.
Linux also gets runs with both threads pinned: to one core, to two cores on one L3
cache, and to two cores with an L3 each. Whichever pinned run looks like the free
one is where the loss comes from.

Every run uses the positions of docs/progress.json. "loaded" starts nproc / 4
processes at once, as a match with Threads=2 does.
"""

import glob
import json
import multiprocessing as mp
import os
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
MOVETIME = {"teams": 200, "ffa": 100}
NETS = {"teams": "net-v5.nnue", "ffa": "net-ffa3.nnue"}


def cpu_list(path):
    """'0-2,48-50' as numbers, or [] where there is no such file."""
    try:
        with open(path) as f:
            text = f.read().strip()
    except OSError:
        return []
    out = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out += range(int(a), int(b or a) + 1)
    return out


def topology():
    """{cpu: (core, L3)}, each named by its lowest cpu. Empty off Linux."""
    out = {}
    for path in glob.glob("/sys/devices/system/cpu/cpu[0-9]*"):
        n = int(path.rsplit("cpu", 1)[1])
        core = cpu_list(path + "/topology/thread_siblings_list")
        l3 = cpu_list(path + "/cache/index3/shared_cpu_list")
        if core:
            out[n] = (min(core), min(l3 or [0]))
    return out


def pairs(topo):
    """{name: (cpu of the first thread, cpu of the second)}."""
    out = {}
    if not hasattr(os, "sched_setaffinity") or not topo:
        return out
    allowed = sorted(os.sched_getaffinity(0) & set(topo))
    if not allowed:
        return out
    a = allowed[0]
    for b in allowed[1:]:
        same_core, same_l3 = (topo[a][k] == topo[b][k] for k in (0, 1))
        name = ("one core" if same_core else
                "two cores, one L3" if same_l3 else "two cores, two L3")
        out.setdefault(name, (a, b))
    return out


def cpu_of(tid):
    """The cpu the thread `tid` of this process runs on, or None: it has ended,
    or this is not Linux."""
    try:
        with open("/proc/self/task/%s/stat" % tid) as f:
            return int(f.read().rsplit(")", 1)[1].split()[36])
    except OSError:
        return None


def run(job):
    """One process: every position once. Returns the sums."""
    mode, threads, pin = job
    from tetrarch import board as B
    from tetrarch import core, nnue, search
    core.load_net(nnue.Net.load(os.path.join(ROOT, "nets", NETS[mode])))
    core.set_hash(16)
    core.set_threads(threads)
    second, work = [None], core.Helpers._run

    def helper(self, *args):
        if pin:
            os.sched_setaffinity(0, {pin[1]})       # 0 is this thread only
        second[0] = threading.get_native_id()
        work(self, *args)

    core.Helpers._run = helper
    if pin:
        os.sched_setaffinity(0, {pin[0]})
    with open(os.path.join(ROOT, "docs", "progress.json")) as f:
        fens = json.load(f)["positions"][mode]
    kind = B.MODE_FFA if mode == "ffa" else B.MODE_TEAMS
    boards = [B.Board.from_fen4(fen, kind) for fen in fens]
    limits = search.Limits(movetime=MOVETIME[mode])
    search.search(boards[0], limits)                # wake everything up once
    out = {"n": 0, "nodes": 0, "secs": 0.0, "depth": 0, "helped": 0, "cpus": []}
    first = threading.get_native_id()

    def look(r):
        # While both threads search, and not in the first moments: at the end the
        # first one has slept and may wake up on another cpu.
        if threads > 1 and r.elapsed * 1000 > MOVETIME[mode] / 20:
            out["cpus"].append((cpu_of(first), cpu_of(second[0])))

    for board in boards:
        core.clear_hash()
        r = search.search(board, limits, look)
        out["n"] += 1
        out["nodes"] += r.nodes
        out["secs"] += r.elapsed
        out["depth"] += r.depth
        out["helped"] += r.helped
    return out


def report(name, rows, topo, base):
    total = {k: sum(r[k] for r in rows) for k in ("n", "nodes", "secs", "depth", "helped")}
    speed = total["nodes"] / total["secs"] / 1e6
    place = ""
    met = [(a, b) for r in rows for a, b in r["cpus"] if a in topo and b in topo]
    if met:
        core = sum(topo[a][0] == topo[b][0] for a, b in met)
        l3 = sum(topo[a][1] == topo[b][1] for a, b in met)
        place = "   same core %d%%, same L3 %d%%" % (100 * core // len(met),
                                                    100 * l3 // len(met))
    print("  %-32s %6.3f Mnps %+6.1f%%   depth %5.2f   %5.1f ms%s" % (
        name, speed, 100 * (speed / (base or speed) - 1), total["depth"] / total["n"],
        1000 * total["secs"] / total["n"], place), flush=True)
    return speed


def main():
    ctx = mp.get_context("spawn")
    topo, many = topology(), max(1, (os.cpu_count() or 4) // 4)
    print("%s, %d threads, python %s" % (sys.platform, os.cpu_count() or 0,
                                         sys.version.split()[0]))
    print("first thread only: nodes a second, completed depth, time used")
    pinned = pairs(topo)
    for mode in ("teams", "ffa"):
        print("%s, movetime %d" % (mode, MOVETIME[mode]), flush=True)
        for load, count in (("alone", 1), ("loaded x%d" % many, many)):
            base = None
            jobs = [("1 thread", 1, None), ("2 threads", 2, None)]
            if count == 1:
                jobs += [("2 threads, " + k, 2, v) for k, v in pinned.items()]
            for name, threads, pin in jobs:
                with ctx.Pool(count) as pool:       # new processes: nothing is left over
                    rows = pool.map(run, [(mode, threads, pin)] * count, chunksize=1)
                speed = report(name + (", " + load if count > 1 else ""), rows, topo, base)
                base = base or speed


if __name__ == "__main__":
    main()
