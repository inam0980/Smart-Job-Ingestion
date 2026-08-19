#!/usr/bin/env bash
# Render build step. `set -o errexit` means a failed migration fails the deploy
# instead of shipping a broken instance.
set -o errexit

pip install -r requirements.txt

# Hash and compress static files for WhiteNoise to serve.
python manage.py collectstatic --no-input

python manage.py migrate

# Seed the database so the deployed URL shows real jobs on first load rather
# than an empty dashboard. `|| true` because a source being down at deploy time
# should not fail the deploy - the Run Ingestion button still works.
python manage.py ingest_jobs || true
