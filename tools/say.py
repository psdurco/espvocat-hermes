#!/usr/bin/env python3
"""Faz o ESPVOCAT interromper o usuário para falar algo importante.

    python3 tools/say.py "Senha do banco expira em 2 minutos!"
    echo "texto" | python3 tools/say.py -
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("text", nargs="*", help="texto a falar (ou '-' para stdin)")
    ap.add_argument("--url", default="http://127.0.0.1:8003/say")
    args = ap.parse_args()
    if args.text == ["-"]:
        text = sys.stdin.read()
    else:
        text = " ".join(args.text)
    text = text.strip()
    if not text:
        print("uso: say.py 'mensagem importante'", file=sys.stderr)
        return 2
    req = urllib.request.Request(
        args.url,
        data=json.dumps({"text": text}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        print(f"erro: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(data, ensure_ascii=False))
    return 0 if data.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
