#!/usr/bin/env bash
# FFA generation 3 on a wide CPU box: self-play, train, screen, confirm.
#
# Why: net-ffa2 beat net-ffa1 by +106.78 +/- 5.32 at fixed time, and its best
# held-out loss came at epoch 1 of 4 -- the sign of a net short of data. This
# run is the same recipe with net-ffa2 as teacher and three times the games
# (docs/AB.md "FFA generation 2" has the recipe it copies).
#
# Stages, each ending at a fixed point of the budget (hours from the start):
#   0  build, selftest (setup.sh)
#   1  pre-flight: 40 games, a 1-epoch train and two 8-game matches with the
#      exact flags of the long stages, so a bad flag dies in minutes, not at
#      hour 3
#   2  self-play: GAMES games at 7,500 nodes, cut by SIGINT at 2.25 h
#      (gen_data.py keeps every finished line)
#   3  cache + training, 4 epochs, cut at 3.5 h. train.py writes net-best.nnue
#      on every held-out improvement, so a cut keeps the best finished epoch.
#   4  screen vs net-ffa2: fixed nodes 20,000, 2,000 games, all cores, cut at
#      4.0 h so it cannot eat the confirm
#   5  confirm vs net-ffa2: movetime 100, 10,000 games, nproc/2 workers, cut
#      at 6 h (match.py keeps the games it logged)
#   6  pack, on ANY exit: ~/tetrarch-ffa3.tar.gz (nets, logs, summary, a few
#      MB) and ~/tetrarch-ffa3-games.jsonl.gz (the self-play, for a later
#      generation)
#
# Both sides of 4 and 5 load an explicit net, never nets/bundle.txt, so the
# A/B is net against net with the same search.
#
# Restart after a dropped box: run the same command again. The start time is
# kept in a file, so the 6 h budget is not reset; a finished stage leaves a
# .done marker and is skipped; self-play resumes its file.
#
# Usage, inside tmux on the box:  scripts/ffa3-box.sh [GAMES [SCREEN_POS CONFIRM_POS]]
# Defaults 300000 500 2500. `scripts/ffa3-box.sh 400 2 2` runs the whole chain
# in about 10 minutes as a test; under 10,000 games every path is tagged
# ffa3-smoke, so the real run never resumes, packs or overwrites a test's files.
set -uo pipefail
cd "$(dirname "$0")/.."

GAMES=${1:-300000}
SP=${2:-500}
CP=${3:-2500}
TAG=ffa3; [ "$GAMES" -lt 10000 ] && TAG=ffa3-smoke
HARD_STOP_H=6
W=$(( $(nproc) / 2 ))  # timed matches: two engines, one core each
OUT=runs/ab
LOGS=runs/logs
STATE=runs/state-$TAG
SUM=$OUT/SUMMARY-$TAG.txt
DATA=runs/games/games_$TAG.jsonl
CACHE=runs/games/cache_$TAG.npz
NETDIR=nets/$TAG
TEACHER=nets/net-ffa2.nnue
BOOK=books/book-ffa20k.txt
mkdir -p "$OUT" "$LOGS" "$STATE" runs/games

# The budget runs from the FIRST start, not from a restart.
[ -f "$STATE/start" ] || date +%s > "$STATE/start"
START=$(cat "$STATE/start")
at() { awk -v s="$START" -v h="$1" 'BEGIN {print int(s + h * 3600)}'; }
left_until() { echo $(( $1 - $(date +%s) )); }
SELFPLAY_END=$(at 2.25)
TRAIN_END=$(at 3.5)
SCREEN_END=$(at 4.0)
DEADLINE=$(at "$HARD_STOP_H")

stamp() { TZ=Europe/Zurich date '+%d.%m %H:%M'; }
stage() {
  local el=$(( $(date +%s) - START ))
  echo; echo ">>> stage $1/6: $2  (elapsed $((el / 3600))h$(printf %02d $((el % 3600 / 60)))m, now $(stamp) Zurich)" | tee -a "$SUM"
}
done_mark() { touch "$STATE/$1.done"; }
is_done() { [ -f "$STATE/$1.done" ]; }

pack() {
  echo; echo ">>> pack $(stamp) Zurich" | tee -a "$SUM"
  local logs=() f
  for f in "$OUT/$TAG"-screen-20k*.jsonl "$OUT/$TAG"-confirm-time*.jsonl \
           "$LOGS/$TAG"-*.txt "$SUM"; do
    [ -f "$f" ] && logs+=("$f")
  done
  [ -d "$NETDIR" ] && logs+=("$NETDIR")
  if tar czf ~/"tetrarch-$TAG.tar.gz" "${logs[@]}"; then
    echo "packed ${#logs[@]} paths" | tee -a "$SUM"
  else
    echo "TAR FAILED -- copy $NETDIR and $OUT/$TAG-* by hand" | tee -a "$SUM"
  fi
  if [ -s "$DATA" ] && [ ! -f ~/"tetrarch-$TAG-games.jsonl.gz" -o "$DATA" -nt ~/"tetrarch-$TAG-games.jsonl.gz" ]; then
    gzip -c "$DATA" > ~/"tetrarch-$TAG-games.jsonl.gz"
  fi
  ls -l ~/"tetrarch-$TAG.tar.gz" ~/"tetrarch-$TAG-games.jsonl.gz" 2>&1 | tee -a "$SUM"
}
trap pack EXIT

echo "FFA gen 3 $( [ -f "$STATE/0.done" ] && echo RESTART || echo start ) $(stamp) Zurich," \
     "$(nproc) cores, $W match workers, $GAMES games asked, hard stop ${HARD_STOP_H} h" \
     "from $(TZ=Europe/Zurich date -d "@$START" '+%d.%m %H:%M')" | tee -a "$SUM"

stage 0 "build, selftest"
# The sync (git fetch + reset) belongs in the command that starts this script,
# not here: bash reads a script as it runs, and a reset that rewrites this file
# mid-run would execute whatever ends up at the old byte offsets.
./setup.sh || { echo "setup failed, nothing run" | tee -a "$SUM"; exit 1; }
for f in "$TEACHER" "$BOOK"; do
  [ -f "$f" ] || { echo "MISSING $f, nothing run" | tee -a "$SUM"; exit 1; }
done
echo "tree $(git rev-parse --short HEAD)" | tee -a "$SUM"
done_mark 0

# RAM: the cache is ~154 bytes a position and ~180 positions a game, and the
# build holds about three copies at its peak. Fewer games beat an OOM kill
# at hour 3.
AVAIL_KB=$(awk '/MemAvailable/ {print $2}' /proc/meminfo)
CAP=$(( ${AVAIL_KB:-0} * 1024 / (3 * 154 * 180) ))
if [ "$CAP" -lt 1000 ]; then
  echo "RAM: could not read MemAvailable or under ~1 GB free ($CAP games); not capping" | tee -a "$SUM"
elif [ "$CAP" -lt "$GAMES" ]; then
  echo "RAM: $((AVAIL_KB / 1048576)) GB available caps the run at $CAP games (asked $GAMES)" | tee -a "$SUM"
  GAMES=$CAP
fi

if ! is_done 1; then
  stage 1 "pre-flight with the long stages' flags"
  P=/tmp/$TAG-preflight; rm -rf "$P"; mkdir -p "$P"
  python3 gen_data.py 40 --mode ffa --nodes 7500 --setup all --net "$TEACHER" \
      --seed 1 --workers 0 --quiet --out "$P/games.jsonl" \
    && python3 train.py --data "$P/games.jsonl" --cache "$P/cache.npz" --epochs 1 \
      --out "$P/net" --quiet \
    && python3 match.py 2 --mode ffa --book "$BOOK" --nodes 20000 --workers 0 \
      --net-a "$P/net/net-best.nnue" --net-b "$TEACHER" --seed 1 --quiet \
      --log "$P/screen.jsonl" \
    && python3 match.py 2 --mode ffa --book "$BOOK" --movetime 100 --workers "$W" \
      --net-a "$P/net/net-best.nnue" --net-b "$TEACHER" --seed 1 --quiet \
      --log "$P/confirm.jsonl" \
    || { echo "PRE-FLIGHT FAILED, nothing long was started" | tee -a "$SUM"; exit 1; }
  echo "pre-flight passed" | tee -a "$SUM"
  done_mark 1
fi

if ! is_done 2; then
  stage 2 "self-play, $GAMES games at 7,500 nodes, cut at 2.25 h"
  # --resume: a restart continues the file instead of refusing to touch it.
  # -k 120: if the pool does not wind down within 2 min of the SIGINT, kill it.
  T=$(left_until "$SELFPLAY_END")
  if [ "$T" -gt 60 ]; then
    timeout -k 120 --signal=INT "$T" \
      python3 gen_data.py "$GAMES" --mode ffa --nodes 7500 --setup all --net "$TEACHER" \
        --seed 2013 --workers 0 --resume --out "$DATA" 2>&1 | tee -a "$LOGS/$TAG-gen.txt"
  fi
  echo "self-play: $(wc -l < "$DATA") games in $DATA" | tee -a "$SUM"
  done_mark 2
fi

if ! is_done 3; then
  stage 3 "cache and training, 4 epochs, cut at 3.5 h"
  # A restart retrains from scratch: an old net-best.nnue would otherwise pass
  # the check below, and a cache older than the data drops the games added since.
  rm -rf "$NETDIR"
  [ "$DATA" -nt "$CACHE" ] && rm -f "$CACHE"
  T=$(left_until "$TRAIN_END")
  [ "$T" -lt 600 ] && T=600   # a late restart still gets one epoch's chance
  timeout -k 120 --signal=INT "$T" \
    python3 train.py --data "$DATA" --cache "$CACHE" --epochs 4 --out "$NETDIR" \
      2>&1 | tee "$LOGS/$TAG-train.txt"
  if [ ! -f "$NETDIR/net-best.nnue" ]; then
    echo "TRAINING LEFT NO NET, stopping (the games are packed)" | tee -a "$SUM"
    exit 1
  fi
  tail -15 "$LOGS/$TAG-train.txt" >> "$SUM"
  md5sum "$NETDIR"/*.nnue | tee -a "$SUM"
  done_mark 3
fi

# run TAG POSITIONS SEED END ARGS...: a match against the teacher, cut at END,
# summarised into $SUM. match.py never overwrites a log (it picks -2, -3 ...),
# so the summary reads the newest file it actually wrote.
run() {
  local tag=$1 pos=$2 seed=$3 end=$4; shift 4
  local left; left=$(left_until "$end")
  if [ "$left" -le 120 ]; then
    echo "--- $tag SKIPPED: its share of the budget is spent" | tee -a "$SUM"
    return 1
  fi
  echo "=== $tag: $((pos * 4)) games, seed $seed, $((left / 60)) min allowed ===" | tee -a "$SUM"
  timeout -k 120 --signal=INT "$left" python3 match.py "$pos" --mode ffa --book "$BOOK" \
    --net-a "$NETDIR/net-best.nnue" --net-b "$TEACHER" --seed "$seed" \
    --log "$OUT/$TAG-$tag.jsonl" "$@"
  local log; log=$(ls -t "$OUT/$TAG-$tag"*.jsonl 2>/dev/null | head -1)
  { echo "log $log"; python3 match.py --summarise "$log"; } >> "$SUM"
}

if ! is_done 4; then
  stage 4 "screen vs net-ffa2, fixed nodes 20,000, cut at 4.0 h"
  run screen-20k "$SP" 13 "$SCREEN_END" --nodes 20000 --workers 0 && done_mark 4
fi

if ! is_done 5; then
  stage 5 "confirm vs net-ffa2, movetime 100, cut at ${HARD_STOP_H} h"
  run confirm-time "$CP" 14 "$DEADLINE" --movetime 100 --workers "$W" && done_mark 5
fi

echo; echo "=== done $(stamp) Zurich ===" | tee -a "$SUM"
cat "$SUM"
