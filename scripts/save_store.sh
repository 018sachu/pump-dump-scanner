#!/usr/bin/env bash
# Commit store/ (daily data, score history, holiday list) to main, retrying if another run pushed first.
# Used by .github/workflows/update.yml. Usage: scripts/save_store.sh "<commit message>"
set -euo pipefail
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add store
if git diff --cached --quiet; then echo "nothing new to save"; exit 0; fi
git commit -q -m "$1"
for attempt in 1 2 3; do
  # Day and score files never clash (one file per date). The only shared file, the holiday list,
  # is just a cache of days with no trading, so on a clash keep this run's copy (-X theirs).
  if git pull -q --rebase -X theirs origin main && git push -q origin HEAD:main; then exit 0; fi
  if [ -d .git/rebase-merge ] || [ -d .git/rebase-apply ]; then git rebase --abort; fi
  sleep $((attempt * 5))
done
exit 1
