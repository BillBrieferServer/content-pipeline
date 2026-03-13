#!/bin/bash
set -e
cd /opt/content-pipeline
source venv/bin/activate

echo "$(date) — Starting discovery..."
python -m agents.discovery

echo "$(date) — Starting processing..."
python -m agents.processing

echo "$(date) — Starting content generation..."
python -m agents.content_gen

echo "$(date) — Generating images..."
python -m agents.image_gen

echo "$(date) — Sending daily email..."
python -m agents.email_delivery

echo "$(date) — Pipeline complete."
