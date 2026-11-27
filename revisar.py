"""Revisión rápida (sin instalar nada): ¿Carlos le mandó algo al bot, o ya le toca salir a un reel de la cola?
Si no, la vuelta termina aquí."""
import json
import os
import urllib.parse
import urllib.request

import cola

AQUI = os.path.dirname(os.path.abspath(__file__))
try:
    offset = int(open(os.path.join(AQUI, "estado", "offset.txt")).read().strip() or 0)
except (FileNotFoundError, ValueError):
    offset = 0
token = os.environ.get("TELEGRAM_TOKEN", "").strip()
hay = False
if token:
    datos = urllib.parse.urlencode({"offset": offset + 1, "limit": 1, "timeout": 0}).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getUpdates", data=datos, timeout=30) as r:
            hay = bool(json.loads(r.read()).get("result"))
    except Exception as e:  # noqa: BLE001
        print("no se pudo revisar Telegram:", e)
print("hay mensajes" if hay else "nada nuevo")
if not hay:
    try:
        with open(os.path.join(AQUI, "estado", "pendientes.json"), encoding="utf-8") as f:
            turno, pid = cola.toca(json.load(f))
        if pid:
            hay = True
            print(f"le toca salir a un reel de la cola (turno de las {turno:%H:%M})")
    except (FileNotFoundError, json.JSONDecodeError, ValueError) as e:
        print("no se pudo revisar la cola:", e)
with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as f:
    f.write(f"hay={'1' if hay else '0'}\n")
