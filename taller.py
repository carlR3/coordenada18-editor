#!/usr/bin/env python3
"""Taller de reels del bot de Noticias de Coordenada 18.

El bot de Noticias (repositorio privado) escoge la noticia y escribe el guion con la línea editorial.
Cuando le toca reel, en vez de armarlo él (eso gasta los minutos de GitHub del repositorio privado),
le manda a este repositorio público solo lo que se va a publicar: el guion, el gancho, la cifra, el
pie y las direcciones de las fotos. Aquí se arma el video con Remotion (voz de Emilio, cortes,
subtítulos) y se publica en Facebook e Instagram. El aviso con los enlaces llega al bot editor.

Lo dispara el flujo .github/workflows/reel.yml (evento «reel_noticias»).
Para probar a mano: python taller.py pedido.json
"""
import datetime as dt
import io
import json
import os
import sys
import tempfile
import traceback

import requests
from PIL import Image

import c18_reel
import editor

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
LIMITE_IG = 50  # publicaciones al día que deja la API de Instagram


def log(*a):
    print(*a, flush=True)


def leer_pedido():
    """El pedido viene en el evento de GitHub (client_payload) o en un archivo, para probar."""
    if len(sys.argv) > 1:
        with open(sys.argv[1], encoding="utf-8") as f:
            return json.load(f)
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        return json.load(f).get("client_payload") or {}


def bajar_foto(f):
    try:
        r = requests.get(f["url"], headers={"User-Agent": UA, "Referer": f.get("referer") or f["url"]},
                         timeout=(8, 25))
        r.raise_for_status()
        img = Image.open(io.BytesIO(r.content))
        img.load()
        return img.convert("RGB")
    except Exception as e:  # noqa: BLE001
        log(f"  no se pudo bajar la foto {f.get('url', '')[:80]}: {e}")
        return None


def cupo_instagram():
    """Cuántas publicaciones le quedan hoy a Instagram (si no se puede saber, se asume que hay cupo)."""
    try:
        d = editor.graph("GET", f"{editor.META_IG_ID}/content_publishing_limit",
                         params={"fields": "quota_usage,config"})
        dato = (d.get("data") or [{}])[0]
        total = (dato.get("config") or {}).get("quota_total", LIMITE_IG)
        return int(total) - int(dato.get("quota_usage", 0))
    except Exception as e:  # noqa: BLE001
        log("  no se pudo ver el cupo de Instagram:", e)
        return LIMITE_IG


def armar_y_publicar(pedido, cid):
    nota = pedido["nota"]
    titulo = nota.get("titulo_limpio") or nota.get("titulo", "")
    fotos = []
    for f in pedido.get("fotos", [])[:3]:
        img = bajar_foto(f)
        if img is not None:
            fotos.append((img, float(f.get("fx", 0.5)), float(f.get("fy", 0.4))))
    if not fotos:
        raise RuntimeError("no se pudo bajar ninguna foto de la noticia")
    carpeta = tempfile.mkdtemp(prefix="reel_noticia_")
    salida = os.path.join(carpeta, "reel.mp4")
    ruta, dur = c18_reel.render(fotos, nota, salida)
    log(f"  reel listo: {dur:.1f} s, {len(fotos)} foto(s)")
    with open(ruta, "rb") as f:
        video = f.read()
    portada = None
    if os.path.exists(c18_reel.ruta_portada(ruta)):
        with open(c18_reel.ruta_portada(ruta), "rb") as f:
            portada = f.read()

    lineas = []
    try:
        lineas.append(f"Facebook: {editor.publicar_facebook_reel(video, nota['pie'], portada)}")
    except Exception as e:  # noqa: BLE001
        log("  Facebook falló:", e)
        lineas.append(f"⚠️ Facebook no salió: {str(e)[:250]}")
    if cupo_instagram() > 2:  # se dejan 2 libres para los reels que publiques tú
        try:
            lineas.append(f"Instagram: {editor.publicar_instagram_reel(video, nota['pie'], c18_reel.PORTADA_SEG * 1000)}")
        except Exception as e:  # noqa: BLE001
            log("  Instagram falló:", e)
            lineas.append(f"⚠️ Instagram no salió: {str(e)[:250]}")
    else:
        lineas.append("⏸️ Instagram: se llegó al límite de publicaciones del día.")
    hora = dt.datetime.now(editor.RD).strftime("%I:%M %p").lstrip("0").lower()
    editor.decir(cid, f"🎬 Reel de Noticias ({hora}): {titulo}\n" + "\n".join(lineas))


def main():
    pedido = leer_pedido()
    if not pedido.get("nota"):
        log("pedido vacío; no hay nada que hacer")
        return
    cid = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    log("Reel de Noticias:", pedido["nota"].get("titulo_limpio", "")[:100])
    try:
        armar_y_publicar(pedido, cid)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        if cid:
            editor.decir(cid, f"⚠️ No se pudo armar el reel de Noticias «{pedido['nota'].get('titulo_limpio', '')[:80]}»: "
                              f"{str(e)[:300]}")
        sys.exit(1)


if __name__ == "__main__":
    main()
