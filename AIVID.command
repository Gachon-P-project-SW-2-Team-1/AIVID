#!/bin/bash
# 더블클릭으로 AIVID를 실행함 (맥)
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
python3 launcher.py
echo
read -n 1 -s -r -p "아무 키나 누르면 창이 닫힙니다."
