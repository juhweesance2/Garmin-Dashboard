#!/usr/bin/env bash
# Commits and pushes data/oura_token.enc on its own, right after it changes. Oura's refresh tokens work once,
# so a new one that never reaches the repository would mean connecting Oura again.
set -euo pipefail
[ -n "$(git status --porcelain -- data/oura_token.enc)" ] || exit 0
git config user.name "github-actions"
git config user.email "actions@github.com"
git add data/oura_token.enc
git commit -m "Renew the Oura sign-in" -- data/oura_token.enc
for wait in 0 5 15 30 60; do
  sleep "$wait"
  git pull --rebase origin main && git push origin HEAD:main && exit 0
done
echo "::error::The renewed Oura sign-in could not be saved. If the next sync can't reach Oura, run Connect Oura again."
exit 1
