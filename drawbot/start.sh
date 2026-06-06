#!/bin/bash
echo "============================================"
echo "  Starting DrawBot..."
echo "============================================"
pip install -r requirements.txt --quiet
python3 server.py &
sleep 2
open http://localhost:5000 2>/dev/null || xdg-open http://localhost:5000
