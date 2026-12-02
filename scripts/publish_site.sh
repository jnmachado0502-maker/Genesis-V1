#!/usr/bin/env bash
# Refresh the website with your latest paper-trading ledger and push it to GitHub.
#   bash scripts/publish_site.sh            # once
#   bash scripts/publish_site.sh --loop     # every 15 minutes (run next to paper_trade.py)
set -euo pipefail
cd "$(dirname "$0")/.."
LEDGER="${LEDGER:-paper}"
publish() {
  python scripts/build_site.py --ledger "$LEDGER"
  git add docs/data.json
  if ! git diff --cached --quiet; then
    git commit -q -m "site: update paper-trading signals $(date -u +%Y-%m-%dT%H:%MZ)"
    git push -q
    echo "published $(date)"
  fi
}
if [[ "${1:-}" == "--loop" ]]; then
  while true; do publish || echo "publish failed, will retry"; sleep 900; done
else
  publish
fi
