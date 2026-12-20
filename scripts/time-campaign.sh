#!/usr/bin/env bash
# Time use at fixed time: screen the depth-start fractions and PartialDepth,
# then confirm the best configuration per mode against the v9 defaults.
#
# Why: at movetime 200 Teams spent 147 ms a move and FFA 29 ms (measured on an
# M-series Mac), because a new depth only starts while 45% (Teams) or 6% (FFA)
# of the budget is unspent, and a depth the clock cuts off is thrown away.
#
# Instrument, the v9 confirm's: FIXED TIME, hash 16, workers nproc / 2,
# both sides nets/bundle.txt. Teams classic movetime 200; FFA on the
# 20,000-position book, movetime 100. (The 17.12.2026 run did not get the book:
# match.py lost it between processes, and FFA ran on random classic openings.
# Fixed since.) Screens 1,000 positions (4,000 games),
# seed 1; confirms 2,500 positions (10,000 games) at seed 2, so the confirm
# is not a replay of the screen that picked it.
#
# Order, one change at a time:
#   Teams  TimeFraction 65, 90 vs 45      -> best (point estimate > 0, else 45)
#          PartialDepth on, at best vs best
#   FFA    FFATimeFraction 15, 30, 60 vs 6 -> best
#          PartialDepth on, at best vs best
#   then one 10,000-game confirm per mode: best configuration vs v9 defaults.
# Picking the max of noisy screens biases its number upward; that is why the
# confirm re-measures at a fresh seed, and only the confirm is a result.
#
# The fractions are measured at MOVETIME. Under a real clock the same change
# also spends more of the game's time early, so a movetime gain is not a
# clock gain until it is measured there.
#
# Usage: scripts/time-campaign.sh [SCREEN_POSITIONS CONFIRM_POSITIONS]
# (defaults 1000 2500; small values are a smoke test of the whole chain).
#
# HARD_STOP_H bounds the whole run: every match is started with whatever is
# left and gets SIGINT at the deadline (match.py keeps the games it logged).
set -uo pipefail
cd "$(dirname "$0")/.."
SP=${1:-1000}
CP=${2:-2500}
HARD_STOP_H=8
DEADLINE=$(( $(date +%s) + HARD_STOP_H * 3600 ))
W=$(( $(nproc) / 2 ))
OUT=runs/ab
SUM=$OUT/SUMMARY-time.txt
mkdir -p "$OUT"

echo "=== sync and build ==="
git fetch origin && git reset --hard origin/main && ./setup.sh --no-install || exit 1
for f in nets/bundle.txt nets/net-v5.nnue nets/net-ffa1.nnue books/book-ffa20k.txt; do
  [ -f "$f" ] || { echo "MISSING $f, nothing run"; exit 1; }
done

TOTAL=9
DONE=0
START=$(date +%s)
progress() {
  DONE=$((DONE + 1))
  local el=$(( $(date +%s) - START ))
  printf '>>> %d/%d matches (%d%%)  elapsed %dh%02dm  now %s\n' \
    "$DONE" "$TOTAL" $((100 * DONE / TOTAL)) \
    $((el / 3600)) $((el % 3600 / 60)) "$(TZ=Europe/Zurich date +%H:%M)"
}

# run TAG POSITIONS SEED MODEARGS... -- OPTS (--opt-a / --opt-b ...)
run() {
  local tag=$1 pos=$2 seed=$3; shift 3
  local left=$(( DEADLINE - $(date +%s) ))
  if [ "$left" -le 60 ]; then
    echo "--- $tag SKIPPED: the ${HARD_STOP_H} h budget is spent" | tee -a "$SUM"
    return 1
  fi
  echo; echo "=== $tag ($((pos * 4)) games, seed $seed, $((left / 60)) min of budget left) ==="
  timeout --signal=INT "$left" python3 match.py "$pos" --log "$OUT/time-$tag.jsonl" \
    --seed "$seed" --hash 16 --workers "$W" \
    --net-a nets/bundle.txt --net-b nets/bundle.txt "$@"
  { echo "== $tag: $* =="; python3 match.py --summarise "$OUT/time-$tag.jsonl"; echo; } >> "$SUM"
  progress
}

elo() {  # point estimate of a finished log, or -999 if it has none
  python3 match.py --summarise "$OUT/time-$1.jsonl" 2>/dev/null \
    | awk '/^Elo/ {print $2; f=1} END {if (!f) print -999}'
}

# best TAGPREFIX DEFAULT V1 V2 ... -> the value whose screen had the highest
# positive point estimate, or DEFAULT if none was positive
best() {
  local pre=$1 val=$2 top=0; shift 2
  for v in "$@"; do
    local e; e=$(elo "$pre$v")
    if awk -v a="$e" -v b="$top" 'BEGIN {exit !(a > b)}'; then top=$e; val=$v; fi
  done
  echo "$val"
}

TEAMS=(--setup classic --movetime 200)
FFA=(--mode ffa --book books/book-ffa20k.txt --movetime 100)

echo "Campaign start $(TZ=Europe/Zurich date '+%d.%m.%Y %H:%M'), hard stop after ${HARD_STOP_H} h, workers $W" | tee "$SUM"

# --- screens ---------------------------------------------------------------
for f in 65 90; do
  run "teams-tf$f" "$SP" 1 "${TEAMS[@]}" --opt-a TimeFraction=$f
done
TF=$(best teams-tf 45 65 90)
echo "Teams fraction picked: $TF" | tee -a "$SUM"
run "teams-pd-tf$TF" "$SP" 1 "${TEAMS[@]}" \
  --opt-a TimeFraction=$TF --opt-a PartialDepth=true --opt-b TimeFraction=$TF
TPD=false
awk -v a="$(elo teams-pd-tf$TF)" 'BEGIN {exit !(a > 0)}' && TPD=true

for f in 15 30 60; do
  run "ffa-ff$f" "$SP" 1 "${FFA[@]}" --opt-a FFATimeFraction=$f
done
FF=$(best ffa-ff 6 15 30 60)
echo "FFA fraction picked: $FF" | tee -a "$SUM"
run "ffa-pd-ff$FF" "$SP" 1 "${FFA[@]}" \
  --opt-a FFATimeFraction=$FF --opt-a PartialDepth=true --opt-b FFATimeFraction=$FF
FPD=false
awk -v a="$(elo ffa-pd-ff$FF)" 'BEGIN {exit !(a > 0)}' && FPD=true

# --- confirms against the v9 defaults --------------------------------------
echo "Confirm configs: Teams TimeFraction=$TF PartialDepth=$TPD;" \
     "FFA FFATimeFraction=$FF PartialDepth=$FPD" | tee -a "$SUM"
run "teams-confirm" "$CP" 2 "${TEAMS[@]}" --opt-a TimeFraction=$TF --opt-a PartialDepth=$TPD
run "ffa-confirm"   "$CP" 2 "${FFA[@]}"   --opt-a FFATimeFraction=$FF --opt-a PartialDepth=$FPD

echo; echo "=== done $(TZ=Europe/Zurich date '+%d.%m.%Y %H:%M') ==="
cat "$SUM"
