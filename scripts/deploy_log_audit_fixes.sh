#!/usr/bin/env bash
# Run by the operator: production is changed only by existing deploy scripts.
# No automatic git commit/push; publish the release note after all four succeed.
set -euo pipefail
KOSTYA_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [[ "$KOSTYA_ROOT" != /home/appuser/dev/kostya ]]; then
  echo 'Run from the primary dev/kostya checkout.' >&2
  exit 1
fi
if [[ $EUID -ne 0 ]]; then
  sudo -v
  exec sudo bash "$0" "$@"
fi
export SKIP_GIT_PUSH=1
export DEPLOY_RUN_USER=appuser
publish_last="${SKIP_ECOSYSTEM_UPDATES:-0}"
export SKIP_ECOSYSTEM_UPDATES=1
# No club schema change or cohort/card backfill is needed for these fixes.
RUN_MIGRATIONS=0 RUN_GIFT_COHORTS=0 RUN_WISH_CARDS_REFRESH=0 \
  bash "$KOSTYA_ROOT/club/scripts/deploy_prod.sh"
# Applies migration 038 to both RU and ES databases before restarting the bots.
bash "$KOSTYA_ROOT/biblia/scripts/deploy_prod.sh"
SKIP_RETENTION=1 bash "$KOSTYA_ROOT/avatar_kostya/scripts/deploy_prod.sh"
SKIP_RETENTION=1 SKIP_ECOSYSTEM_UPDATES="$publish_last" \
  bash "$KOSTYA_ROOT/agency/scripts/deploy_prod.sh"
supervisorctl status bots:club_bot bots:biblia_bot biblia_es avatar:avatar_kostya agency
