#!/usr/bin/env bash
# The v12 candidates on two wide CPU boxes, about seven hours each, cut at 7.75.
#
# Box 1, one change at a time, 10,000 games each, both sides the same tree:
#   malus     Teams  History + HistoryMalus on against off
#   quiesce   FFA    FFAQuiesce on against off
#   tempo     FFA    FFATempo on against off
#   rfp100    Teams  RFPMargin 100 against 150
#   rules     FFA    this tree against v11. v11 does not know the corrected rules: in
#                    300 test games it made 13 illegal moves. Those games are not
#                    scored and take their rotation with them.
#   null      FFA    this tree against itself
# Box 2:
#   net-ffa4  FFA    300,000 self-play games under the corrected rules with net-ffa3
#                    as teacher, training, a 2,000 game screen at 20,000 nodes and a
#                    10,000 game confirm against net-ffa3 (ffa3-box.sh's recipe)
#   threads   Teams  Threads 2 against 1, 4,000 games
#   threads   FFA    Threads 2 against 1, 4,000 games
#   both      FFA    FFATempo on against off with FFAQuiesce on both sides, 10,000
#                    games. The two repair much of the same fault, so "tempo" does
#                    not say what this one does.
#
# It ran on 24.12.2026 with tree 99161ca. Since then History, HistoryMalus and FFATempo
# are on by default, so "malus", "tempo" and "both" need the options off for side B
# (--opt-b), or they play the same engine twice.
#
# Instrument: FIXED TIME, hash 16, workers nproc / 2. Teams classic from random
# openings at movetime 200, FFA from books/book-ffa20k.txt at movetime 100. The
# Threads matches need two cores for one engine, so they get nproc / 4 workers and
# cannot be pooled with the others. A match runs on one box from start to end.
#
# Order: what could be a gain first, so a slow box loses the null and not a
# candidate. Every stage is cut at a fixed hour from the start and match.py keeps
# the games it logged. Whatever happens, ~/tetrarch-v12-boxN.tar.gz is packed at
# the end.
#
# A second start after a dropped box continues: the start time is in a file and a
# finished stage leaves a marker. Usage, inside tmux:
#   scripts/v12-box.sh 1        scripts/v12-box.sh 2
#   scripts/v12-box.sh 1 smoke  the same chain with a few games a stage, under
#                               its own file names
set -uo pipefail
cd "$(dirname "$0")/.."

BOX=${1:-}
case "$BOX" in 1|2) ;; *) echo "usage: scripts/v12-box.sh 1|2 [smoke]"; exit 2 ;; esac
TAG=v12-box$BOX
FULL=2500 THREAD=1000 SCREEN=500 GAMES=300000 EPOCHS=4
if [ "${2:-}" = smoke ]; then
  TAG=$TAG-smoke FULL=2 THREAD=2 SCREEN=2 GAMES=60 EPOCHS=1
fi
HARD_STOP_H=7.75
W=$(( $(nproc) / 2 ))
W4=$(( $(nproc) / 4 ))
OUT=runs/ab LOGS=runs/logs STATE=runs/state-$TAG
SUM=$OUT/SUMMARY-$TAG.txt
DATA=runs/games/games_$TAG.jsonl CACHE=runs/games/cache_$TAG.npz
NETDIR=nets/$TAG
TEACHER=nets/net-ffa3.nnue
BOOK=books/book-ffa20k.txt
OLD=runs/v11
mkdir -p "$OUT" "$LOGS" "$STATE" runs/games

[ -f "$STATE/start" ] || date +%s > "$STATE/start"
START=$(cat "$STATE/start")
left() { awk -v s="$START" -v h="$1" -v n="$(date +%s)" 'BEGIN {print int(s + h * 3600 - n)}'; }
stamp() { TZ=Europe/Zurich date '+%d.%m %H:%M'; }
say() { echo "$*" | tee -a "$SUM"; }
stage() {
  local el=$(( $(date +%s) - START ))
  echo; say ">>> $1  (elapsed $((el / 3600))h$(printf %02d $((el % 3600 / 60)))m, now $(stamp) Zurich)"
}
is_done() { [ -f "$STATE/$1.done" ]; }
mark() { touch "$STATE/$1.done"; }

pack() {
  stage "pack"
  local files=("$SUM") f
  for f in "$OUT/$TAG"-*.jsonl "$LOGS/$TAG"-*.txt; do [ -f "$f" ] && files+=("$f"); done
  [ -d "$NETDIR" ] && files+=("$NETDIR")
  tar czf ~/"tetrarch-$TAG.tar.gz" "${files[@]}" \
    || say "TAR FAILED, copy $OUT/$TAG-* and $NETDIR by hand"
  [ -s "$DATA" ] && gzip -c "$DATA" > ~/"tetrarch-$TAG-games.jsonl.gz"
  ls -l ~/tetrarch-"$TAG"*.gz
}
trap pack EXIT

# match NAME POSITIONS SEED END_HOUR ARGS...
# match.py never writes over a log (it picks -2, -3 ...), so the newest is read.
match() {
  local name=$1 pos=$2 seed=$3 t log; t=$(left "$4"); shift 4
  is_done "$name" && return 0
  if [ "$t" -le 300 ]; then say "--- $name SKIPPED, its time is spent"; return 1; fi
  stage "$name: $((pos * 4)) games, seed $seed, at most $((t / 60)) min"
  timeout -k 120 --signal=INT "$t" python3 match.py "$pos" --seed "$seed" --hash 16 \
    --log "$OUT/$TAG-$name.jsonl" "$@"
  log=$(ls -t "$OUT/$TAG-$name"*.jsonl 2>/dev/null | head -1)
  [ -n "$log" ] || { say "$name LEFT NO LOG"; return 1; }
  { echo "$*"; python3 match.py --summarise "$log"; } >> "$SUM"
  mark "$name"
}
TEAMS=(--mode teams --setup classic --movetime 200 --net-a nets/bundle.txt --net-b nets/bundle.txt)
FFA=(--mode ffa --book "$BOOK" --movetime 100 --net-a nets/bundle.txt --net-b nets/bundle.txt)

say "start $(stamp) Zurich, $TAG, $(nproc) threads, $W match workers, hard stop $HARD_STOP_H h"
say "$(grep -m1 'model name' /proc/cpuinfo 2>/dev/null | cut -d: -f2-)"
if ! is_done build; then
  stage "build and full selftest"
  # The selftest runs here on purpose: this is another CPU and compiler than the
  # one the code was written on.
  ./setup.sh 2>&1 | tee "$LOGS/$TAG-setup.txt" || { say "SETUP OR SELFTEST FAILED, nothing run"; exit 1; }
  mark build
fi
say "tree $(git rev-parse --short HEAD), $(printf 'bench\nquit\n' | python3 uci.py | tail -1)"
for f in "$TEACHER" "$BOOK" nets/bundle.txt; do
  [ -f "$f" ] || { say "MISSING $f, nothing run"; exit 1; }
done

if [ "$BOX" = 1 ]; then
  if ! is_done v11; then
    stage "build v11"
    rm -rf runs/v11
    { git clone -q --branch v11 . "$OLD" && (cd "$OLD" && ./setup.sh --no-test --no-install); } \
      > "$LOGS/$TAG-v11.txt" 2>&1 || { say "v11 DID NOT BUILD, see $LOGS/$TAG-v11.txt"; exit 1; }
    mark v11
  fi
  match malus   $FULL 121 1.45 "${TEAMS[@]}" --workers "$W" --opt-a History=true --opt-a HistoryMalus=true
  match quiesce $FULL 122 2.75 "${FFA[@]}"   --workers "$W" --opt-a FFAQuiesce=true
  match tempo   $FULL 130 4.0  "${FFA[@]}"   --workers "$W" --opt-a FFATempo=true
  match rfp100  $FULL 123 5.25 "${TEAMS[@]}" --workers "$W" --opt-a RFPMargin=100
  match rules   $FULL 124 6.5  "${FFA[@]}"   --workers "$W" --engine-b "python3 $OLD/uci.py"
  match null    $FULL 125 $HARD_STOP_H "${FFA[@]}" --workers "$W"
else
  # Memory: a cached position is ~154 bytes, a game ~180 of them, and the build
  # holds about three copies. Fewer games beat an OOM kill three hours in.
  KB=$(awk '/MemAvailable/ {print $2}' /proc/meminfo 2>/dev/null)
  CAP=$(( ${KB:-0} * 1024 / (3 * 154 * 180) ))
  if [ "$CAP" -ge 1000 ] && [ "$CAP" -lt "$GAMES" ]; then
    say "RAM: capped at $CAP games, $GAMES wanted"; GAMES=$CAP
  fi
  if ! is_done games; then
    stage "self-play, $GAMES games at 7,500 nodes, cut at 1.6 h"
    timeout -k 120 --signal=INT "$(left 1.6)" \
      python3 gen_data.py "$GAMES" --mode ffa --nodes 7500 --setup all --net "$TEACHER" \
        --seed 4013 --workers 0 --resume --out "$DATA" 2>&1 | tee -a "$LOGS/$TAG-gen.txt"
    say "self-play: $(wc -l < "$DATA") games"
    mark games
  fi
  if ! is_done train; then
    stage "training, $EPOCHS epochs, cut at 3.3 h"
    rm -rf nets/"$TAG"
    [ "$DATA" -nt "$CACHE" ] && rm -f "$CACHE"
    T=$(left 3.3); [ "$T" -lt 900 ] && T=900
    timeout -k 120 --signal=INT "$T" \
      python3 train.py --data "$DATA" --cache "$CACHE" --epochs "$EPOCHS" --out "$NETDIR" \
        2>&1 | tee "$LOGS/$TAG-train.txt"
    tail -12 "$LOGS/$TAG-train.txt" >> "$SUM"
    [ -f "$NETDIR/net-best.nnue" ] && mark train
  fi
  if is_done train; then
    NET=(--mode ffa --book "$BOOK" --net-a "$NETDIR/net-best.nnue" --net-b "$TEACHER")
    match net-screen $SCREEN 126 3.6 "${NET[@]}" --nodes 20000 --workers 0
    # A net this far behind at equal nodes does not come back at equal time. The
    # hour goes to the Threads matches then.
    E=$(python3 match.py --summarise "$(ls -t "$OUT/$TAG-net-screen"*.jsonl | head -1)" \
        | awk '/^Elo/ {print $2 + 0}')
    if [ "$FULL" -gt 100 ] && awk -v e="${E:-0}" 'BEGIN {exit !(e < -20)}'; then
      say "net-ffa4 is at $E in the screen: no confirm"
    else
      match net-confirm $FULL 127 4.75 "${NET[@]}" --movetime 100 --workers "$W"
    fi
  else
    say "TRAINING LEFT NO NET, on to the Threads matches"
  fi
  match threads-teams $THREAD 128 5.6 "${TEAMS[@]}" --workers "$W4" --opt-a Threads=2
  match threads-ffa   $THREAD 129 6.5 "${FFA[@]}" --workers "$W4" --opt-a Threads=2
  match both    $FULL 131 $HARD_STOP_H "${FFA[@]}" --workers "$W" \
    --opt-a FFAQuiesce=true --opt-a FFATempo=true --opt-b FFAQuiesce=true
fi
stage "all stages through"
