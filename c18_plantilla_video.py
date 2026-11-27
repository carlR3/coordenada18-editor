"""Plantilla de reel de video de Coordenada 18 (4:5, 1080x1350), igual a la que Carlos hace en Canva.

Arriba va el video. Encima: el logo (solo el círculo) arriba a la derecha, el recorte del personaje
(opcional) abajo a un lado, la banda azul con franja roja, la pestaña NACIONALES/INTERNACIONALES,
la sirena 🚨 y el título en blanco con <a>…</a> en amarillo.
"""
import json
import os
import subprocess

from PIL import Image, ImageDraw, ImageFilter

import c18_render as R

W, H = 1080, 1350
AQUI = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.join(AQUI, "logo_circulo.png")
MAX_MB = 18  # Telegram deja a los bots bajar hasta 20 MB (hace falta para publicar después)
MAX_SEG = 180


def medidas_banda(titulo, alerta):
    """Mismo cálculo que la plantilla de imagen: título lo más grande posible hasta 3 líneas."""
    R.asegurar_fuentes()
    toks = R.tokens(titulo)
    ancho = W - 66 - 44
    for tam in range(46, 28, -2):
        f = R.fuente("Montserrat.ttf", tam, 720)
        trk = tam * 0.085
        em = int(tam * 1.05) if alerta else 0
        lineas = R.maquetar(toks, f, trk, ancho, em + (tam * 0.45 if alerta else 0))
        if len(lineas) <= 3:
            break
    alto_linea = int(tam * 1.38)
    banda_alto = 44 + alto_linea * len(lineas) + 30
    return {"tam": tam, "f": f, "trk": trk, "em": em, "lineas": lineas, "alto_linea": alto_linea,
            "banda_y": H - banda_alto, "banda_alto": banda_alto}


def capa(titulo, categoria, alerta, recorte=None, lado="derecha", salida="capa.png"):
    """Dibuja todo lo que va encima del video, con el resto transparente. Devuelve banda_y."""
    m = medidas_banda(titulo, alerta)
    banda_y, banda_alto = m["banda_y"], m["banda_alto"]
    lienzo = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    # recorte del personaje (PNG con fondo transparente), apoyado sobre la banda
    if recorte and os.path.exists(recorte):
        p = Image.open(recorte).convert("RGBA")
        caja = p.getbbox()
        if caja:
            p = p.crop(caja)
        alto = int(H * 0.30)
        p = p.resize((max(1, int(p.width * alto / p.height)), alto), Image.LANCZOS)
        if p.width > W * 0.45:
            p = p.resize((int(W * 0.45), int(p.height * W * 0.45 / p.width)), Image.LANCZOS)
        x = 10 if lado == "izquierda" else W - p.width - 10
        y = banda_y - p.height + 4
        sombra = Image.new("RGBA", lienzo.size, (0, 0, 0, 0))
        sombra.paste((0, 0, 0, 120), (x + 6, y + 6), p.split()[3])
        lienzo = Image.alpha_composite(lienzo, sombra.filter(ImageFilter.GaussianBlur(10)))
        lienzo.alpha_composite(p, (x, y))

    # banda azul con degradado + franja roja
    banda = Image.new("RGBA", (W, banda_alto))
    db = ImageDraw.Draw(banda)
    for x in range(W):
        t = x / W
        db.line([(x, 0), (x, banda_alto)], fill=tuple(int(R.NAVY_L[i] * (1 - t) + R.NAVY_R[i] * t)
                                                      for i in range(3)) + (255,))
    db.rectangle([0, 0, 34, banda_alto], fill=R.ROJO + (255,))
    lienzo.alpha_composite(banda, (0, banda_y))
    d = ImageDraw.Draw(lienzo)

    # pestaña de categoría
    fc = R.fuente("Montserrat.ttf", 24, 800)
    cat = categoria.upper()
    wc = R.ancho_txt(fc, cat, 2.2)
    tx0, ty0, th, sk = 66, banda_y - 20, 40, 14
    tx1 = tx0 + wc + 70
    d.polygon([(tx0 + sk, ty0), (tx1 + sk, ty0), (tx1, ty0 + th), (tx0, ty0 + th)], fill=R.BLANCO)
    R.dibujar_txt(d, tx0 + 35 + sk / 2, ty0 + 6, cat, fc, R.ROJO, 2.2)

    # título (con la sirena si es alerta)
    f, trk, em, tam = m["f"], m["trk"], m["em"], m["tam"]
    sirena = Image.open(os.path.join(R.FD, "sirena.png")).convert("RGBA") if alerta else None
    y = banda_y + 40
    asc = f.getbbox("H")
    for i, linea in enumerate(m["lineas"]):
        x = 66
        if i == 0 and sirena:
            s = sirena.resize((em, em), Image.LANCZOS)
            lienzo.alpha_composite(s, (int(x), int(y + asc[1] + (asc[3] - asc[1]) / 2 - em / 2)))
            d = ImageDraw.Draw(lienzo)
            x += em + tam * 0.45
        for j, (w, c, pg) in enumerate(linea):
            if j > 0:
                x += trk if pg else f.getlength(" ") + 2 * trk
            x = R.dibujar_txt(d, x, y, w, f, c, trk) - trk
        y += m["alto_linea"]

    # logo (solo el círculo), arriba a la derecha, con borde blanco y sombra
    if os.path.exists(LOGO):
        lg = Image.open(LOGO).convert("RGBA")
        lg.thumbnail((170, 170), Image.LANCZOS)
        marco = Image.new("RGBA", (lg.width + 16, lg.height + 16), (0, 0, 0, 0))
        marco.alpha_composite(lg, (8, 8))
        lg = marco
        pos = (W - 50 - lg.width, 150)
        alfa = lg.split()[3].filter(ImageFilter.MaxFilter(7))
        borde = Image.new("RGBA", lg.size, (255, 255, 255, 0))
        borde.putalpha(alfa)
        sombra = Image.new("RGBA", lienzo.size, (0, 0, 0, 0))
        sombra.paste(Image.new("RGBA", lg.size, (0, 0, 0, 150)), (pos[0] + 3, pos[1] + 5), alfa)
        lienzo = Image.alpha_composite(lienzo, sombra.filter(ImageFilter.GaussianBlur(6)))
        lienzo.alpha_composite(borde, pos)
        lienzo.alpha_composite(lg, pos)

    lienzo.save(salida)
    return banda_y


def info_video(ruta):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,width,height,r_frame_rate:stream_tags=rotate:stream_side_data=rotation"
                        ":format=duration", "-of", "json", ruta], capture_output=True, text=True)
    d = json.loads(r.stdout or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
    w, h = int(v.get("width", 0)), int(v.get("height", 0))
    rot = 0
    try:
        rot = int((v.get("tags") or {}).get("rotate", 0))
    except ValueError:
        pass
    for sd in v.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(sd["rotation"])
    if abs(rot) in (90, 270):
        w, h = h, w
    try:
        a, b = v.get("r_frame_rate", "30/1").split("/")
        fps = float(a) / float(b)
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    return {"w": w, "h": h, "fps": fps, "dur": float(d.get("format", {}).get("duration", 0) or 0),
            "audio": any(s.get("codec_type") == "audio" for s in d.get("streams", []))}


def encaje(w, h, area_h, foco_x=0.5):
    """Cómo meter el video en la zona de arriba (1080 x area_h): llenándola si el recorte es poco,
    o a lo ancho con negro arriba y abajo si es muy horizontal (como hace Carlos)."""
    s = max(W / w, area_h / h)
    if 1 - W / (w * s) <= 0.35 and 1 - area_h / (h * s) <= 0.35:
        sw, sh = int(w * s + 0.5) // 2 * 2, int(h * s + 0.5) // 2 * 2
        cx = int(min(max(foco_x * sw - W / 2, 0), sw - W)) // 2 * 2
        cy = (sh - area_h) // 2 // 2 * 2
        return {"scale": (sw, sh), "crop": (W, area_h, cx, cy), "pad_y": 0}
    s = W / (w * 0.65) if w / h > W / area_h else area_h / h  # muy ancho o muy alto
    sw, sh = int(w * s + 0.5) // 2 * 2, int(h * s + 0.5) // 2 * 2
    cw, ch = min(W, sw), min(area_h, sh)
    cx = int(min(max(foco_x * sw - cw / 2, 0), sw - cw)) // 2 * 2
    cy = (sh - ch) // 2 // 2 * 2
    pad_x = (W - cw) // 2 // 2 * 2
    pad_y = (area_h - ch) // 2 // 2 * 2
    return {"scale": (sw, sh), "crop": (cw, ch, cx, cy), "pad_y": pad_y, "pad_x": pad_x}


def armar_reel(video, titulo, categoria, alerta, salida, recorte=None, lado="derecha", foco_x=0.5, carpeta=".",
               inicio=0.0, largo=None):
    """Arma el reel con el pedazo que empieza en «inicio» y dura «largo» segundos. Devuelve (ruta, duración)."""
    info = info_video(video)
    if not info["w"]:
        raise RuntimeError("no se pudo leer el video")
    ruta_capa = os.path.join(carpeta, "capa.png")
    banda_y = capa(titulo, categoria, alerta, recorte, lado, ruta_capa)
    area_h = (banda_y + 10) // 2 * 2
    e = encaje(info["w"], info["h"], area_h, foco_x)
    total = info["dur"] or MAX_SEG
    inicio = max(0.0, min(float(inicio or 0), max(0.0, total - 2)))
    dur = min(total - inicio, float(largo or MAX_SEG), MAX_SEG)
    # que pese menos de 18 MB
    kbps = int(min(4500, max(700, (MAX_MB * 8 * 1000 / max(dur, 1)) - 140)))
    cw, ch, cx, cy = e["crop"]
    filtro = (f"[0:v]scale={e['scale'][0]}:{e['scale'][1]}:flags=lanczos,crop={cw}:{ch}:{cx}:{cy},"
              f"pad={W}:{H}:{e.get('pad_x', 0)}:{e['pad_y']}:black,setsar=1,fps={min(30, round(info['fps']) or 30)}[v];"
              f"[v][1:v]overlay=0:0:format=auto,format=yuv420p[out]")
    if info["audio"]:  # entrada y salida suaves para que el corte no suene a golpe
        filtro += (f";[0:a:0]afade=t=in:d=0.15,afade=t=out:st={max(0.0, dur - 0.4):.2f}:d=0.4,"
                   "aresample=44100[a]")
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if inicio > 0:
        cmd += ["-ss", f"{inicio:.2f}"]
    cmd += ["-i", video, "-i", ruta_capa, "-filter_complex", filtro, "-map", "[out]"]
    if info["audio"]:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "128k", "-ac", "2"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.3)}k",
            "-bufsize", f"{kbps * 2}k", "-t", f"{dur:.2f}", "-movflags", "+faststart", salida]
    subprocess.run(cmd, check=True, timeout=900)
    if os.path.getsize(salida) > MAX_MB * 1024 * 1024:  # por si acaso: una pasada más liviana
        menor = salida.replace(".mp4", "_l.mp4")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", salida, "-c:v", "libx264", "-preset", "veryfast",
                        "-b:v", f"{int(kbps * 0.7)}k", "-c:a", "copy", "-movflags", "+faststart", menor], check=True)
        os.replace(menor, salida)
    return salida, dur


def copia_para_analizar(video, salida):
    """Copia chiquita (360p, 2 cuadros por segundo, audio mono) para que Gemini la vea y la escuche."""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-t", str(MAX_SEG),
                    "-vf", "scale=-2:360,fps=2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "32",
                    "-c:a", "aac", "-b:a", "40k", "-ac", "1", "-movflags", "+faststart", salida],
                   check=True, timeout=300)
    return salida
