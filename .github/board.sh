#!/usr/bin/env bash
# Reads or sets fields of this repository's items on the RINF apps project board
# (https://github.com/orgs/Matdata-eu/projects/4) through the Board workflow
# (.github/workflows/board.yml), using only the REST API, and prints the result as a
# tab-separated table.
#
#   .github/board.sh                                   open items of rinf-atlas on the board
#   .github/board.sh all                               every item, closed too
#   .github/board.sh 42                                one item
#   .github/board.sh 42 'Worker=Builder 1; Status=In progress'
#   .github/board.sh 42 'Worker='                      clears Worker
#
# The board is shared with other apps; items of other repositories are refused. The run's log is
# public. Needs gh, signed in with a token that may run workflows. -R owner/repo (or BOARD_REPO)
# runs the workflow of another repository, such as a fork.
#
# One call at a time per agent, and never several in parallel: every agent's
# gh and the workflow's token count against GitHub's hourly API limits, and
# runs wait in one runner's queue anyway. A call waits for its run with few
# requests (one every 15 to 60 s, about 15 for a run that waits 10 minutes in
# the queue) and gives up after BOARD_WAIT seconds (2700 by default). It does
# not start a run when fewer than BOARD_MIN_REQUESTS (500 by default) of gh's
# hourly API requests are left, and says when they come back (exit 3).
#
# Field and option names are those of the board; a value that is not an option
# is refused with the valid options. -h or --help prints this text. Arguments
# that are not one of the forms above are refused here, without starting a run.
# Exits 0 when every change was made, 1 when the run failed (or could not be
# started), 2 on input that was refused (here or by the workflow), 3 when the API
# limit is too low to start a run, 4 when the run was started but its end was not
# seen: it may still make the change, so read the item again later instead of
# starting the same change again. One call starts at most one run.
set -euo pipefail

usage() { sed -n '2,/^set -euo/{/^set -euo/d; s/^# \{0,1\}//; p}' "$0"; }
refuse() {
  echo "board.sh: $1 (board.sh --help shows the forms)" >&2
  exit 2
}

repo=${BOARD_REPO:-Matdata-eu/rinf-atlas}
case ${1:-} in
  -h | --help)
    usage
    exit 0
    ;;
  -R)
    [[ $# -ge 2 && $2 =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || refuse "-R needs owner/repo"
    repo=$2
    shift 2
    ;;
esac
[[ $# -le 2 ]] || refuse "too many arguments: $*"
item=${1:-}
# "", all, 42, #42, repo#42 or owner/repo#42, as the workflow takes them.
[[ $item == '' || ${item,,} == all || $item =~ ^((([A-Za-z0-9_.-]+/)?[A-Za-z0-9_.-]+)?#)?[0-9]+$ ]] ||
  refuse "\"$item\" is not an item (a number, repo#number or all)"
set_fields=${2:-}
if [[ -n $set_fields ]]; then
  [[ $item != '' && ${item,,} != all ]] || refuse "fields can only be set on one item"
  IFS=';' read -ra changes <<<"$set_fields"
  for change in "${changes[@]}"; do
    [[ -z ${change//[[:space:]]/} || $change == *=* ]] || refuse "\"${change# }\" is not Field=Value"
  done
fi
# A bare number means an item of this checkout's repository.
if [[ $item =~ ^[0-9]+$ ]] && url=$(git -C "$(dirname "$0")" remote get-url origin 2>/dev/null); then
  item="$(sed -E 's#\.git$##; s#^.*/##' <<<"$url")#$item"
fi
set_fields=${2:-}
request="$(date +%s)-$RANDOM$RANDOM"

# Below BOARD_MIN_REQUESTS of the hour's API requests, start nothing: a run that then fails on
# the limit emails the token's owner, and the polls below would use up what is left.
# Reading the limit does not count against it.
read -r left reset < <(gh api rate_limit --jq '.resources.core | "\(.remaining) \(.reset)"')
if ((left < ${BOARD_MIN_REQUESTS:-500})); then
  echo "board.sh: only $left GitHub API requests left this hour; nothing started." \
    "They come back at $(date -d "@$reset" '+%H:%M %Z' 2>/dev/null || echo "$reset (epoch)")." >&2
  exit 3
fi

# BOARD_REF runs the workflow of another branch, to try a change to it.
branch=${BOARD_REF:-$(gh api "repos/$repo" --jq .default_branch)}
unconfirmed() {
  echo "board.sh: dispatched, not confirmed: $1." \
    "The run may still make the change: read the item again later instead of starting it again." >&2
  exit 4
}
# The dispatch answers with the run it started (return_run_details), so the run need not be
# found in the list of runs, which lagged by minutes while GitHub Actions was degraded.
# It is never sent twice.
errors=$(mktemp)
trap 'rm -f "$errors"' EXIT
if ! dispatched=$(gh api -X POST "repos/$repo/actions/workflows/board.yml/dispatches" \
  -f ref="$branch" -f "inputs[item]=$item" -f "inputs[set]=$set_fields" \
  -f "inputs[request]=$request" -F return_run_details=true 2>"$errors"); then
  cat "$errors" >&2
  # A server error can come after the run was made; anything else started nothing.
  grep -q 'HTTP 5[0-9][0-9]' "$errors" && unconfirmed "GitHub answered the dispatch with an error"
  echo "board.sh: the run was not started" >&2
  exit 1
fi
# {"workflow_run_id":123,...}, or nothing where GitHub does not name the run (204).
run=$(sed -nE 's/.*"workflow_run_id": *([0-9]+).*/\1/p' <<<"$dispatched")

# Waits with few requests: a run can sit in the runner's queue for many minutes, and a poll
# every 2 s used up the hour's requests of every agent at once.
until=$((SECONDS + ${BOARD_WAIT:-2700}))
# Only when the dispatch did not name its run: look for it by the request in its name, until
# BOARD_WAIT. A failed poll is only a poll that saw nothing.
wait=3
while [[ -z $run ]]; do
  if ((SECONDS >= until)); then
    unconfirmed "the run did not show up in $repo within ${BOARD_WAIT:-2700} s"
  fi
  sleep "$wait"
  run=$(gh api "repos/$repo/actions/workflows/board.yml/runs?event=workflow_dispatch&per_page=30" \
    --jq ".workflow_runs[] | select(.display_title | endswith(\"[$request]\")) | .id" 2>/dev/null |
    head -n1) || run=
  wait=$((wait < 60 ? wait * 2 : 60))
done

# The run can show completed a moment before its conclusion is filled in. Its first check
# comes soon, as most runs start at once and end in seconds; then less and less often.
conclusion=
wait=10
while :; do
  sleep "$wait"
  conclusion=$(gh api "repos/$repo/actions/runs/$run" \
    --jq 'if .status == "completed" then .conclusion // "" else "" end' 2>/dev/null) || conclusion=
  [[ -n $conclusion ]] && break
  if ((SECONDS >= until)); then
    unconfirmed "run still waiting after ${BOARD_WAIT:-2700} s: https://github.com/$repo/actions/runs/$run"
  fi
  wait=$((wait < 60 ? wait + 10 : 60))
done

log=$(for job in $(gh api "repos/$repo/actions/runs/$run/jobs" --jq '.jobs[].id'); do
  gh api "repos/$repo/actions/jobs/$job/logs"
done | sed -E 's/^[0-9-]+T[0-9:.]+Z ?//')

grep -E '^##\[(notice|warning|error)\]' <<<"$log" | sed -E 's/^##\[([a-z]+)\]/\1: /' >&2 || true
sed -n '/^----- board result -----$/,/^----- end -----$/{//!p}' <<<"$log"

if [[ $conclusion != success ]]; then
  echo "board.sh: run $conclusion: https://github.com/$repo/actions/runs/$run" >&2
  exit 1
fi
if grep -q '^board rejected: ' <<<"$log"; then
  echo "board.sh: not everything was done: https://github.com/$repo/actions/runs/$run" >&2
  exit 2
fi
