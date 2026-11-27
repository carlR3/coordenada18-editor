#!/usr/bin/env python3
"""Editor de reels de Coordenada 18 (bot de Telegram).

Carlos le manda un video o un enlace (TikTok, Instagram, Facebook, X…) al bot, y si quiere, una nota.
El bot:
  1. Lo ve y lo escucha con Gemini, busca la noticia en Google Noticias para confirmarla.
  2. Escoge el pedazo más fuerte (escena: 10-20 s; alguien argumentando: hasta 50 s; nunca más de 60).
  3. Escribe el título (con amarillo), el pie y los hashtags con las reglas de Coordenada 18.
  4. Arma el reel 4:5 en la plantilla (banda azul, pestaña, sirena, logo y recorte del personaje).
  5. Lo manda a Telegram con un pronóstico (pinta para pegar / normal / flojo, y por qué) y los botones
     Publicar / Descartar.
  6. Al tocar Publicar: reel en Facebook e Instagram, y video en TikTok (si está Zernio).

Para cambiar algo: responder al reel con el título nuevo (lo que vaya entre *asteriscos* sale en amarillo),
o con "completo", "desde 0:12", "hasta 0:40", "sin recorte", "con Bukele", "internacionales", "sin sirena".
Para guardar un recorte: mandar el PNG como ARCHIVO con el pie "recorte Nombre Apellido".

Variables de entorno: TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, GEMINI_API_KEY, META_PAGE_TOKEN,
META_PAGE_ID, META_IG_ID, ZERNIO_API_KEY (opcional), GEMINI_MODEL (opcional).
"""
import base64
import datetime as dt
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import unicodedata
from urllib.parse import quote_plus

import feedparser
import requests

import c18_plantilla_video as P
import cola

AQUI = os.path.dirname(os.path.abspath(__file__))
ESTADO = os.path.join(AQUI, "estado")
PENDIENTES = os.path.join(ESTADO, "pendientes.json")
OFFSET = os.path.join(ESTADO, "offset.txt")
RECORTES = os.path.join(AQUI, "recortes")
TRABAJO = os.path.join(AQUI, "trabajo")
GRAPH = "https://graph.facebook.com/v27.0"
META_PAGE_ID = os.getenv("META_PAGE_ID", "").strip() or "1298846173302318"   # Coordenada 18 Noticias
META_IG_ID = os.getenv("META_IG_ID", "").strip() or "17841472866386352"      # @coordenada18
ZERNIO = "https://zernio.com/api/v1"
MODELOS = ["gemini-flash-latest", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
MAX_MB_TELEGRAM = 20
LIMITE_SEGUNDOS = 18 * 60  # GitHub corta a los 25 minutos
RD = dt.timezone(dt.timedelta(hours=-4))


def log(*a):
    print(*a, flush=True)


def sin_tildes(t):
    return "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")


def _leer_json(ruta, defecto):
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return defecto


def _guardar_json(ruta, datos):
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=1)


# ----------------------------------------------------------------------------- Telegram

def tg(metodo, timeout=60, **kw):
    token = os.environ["TELEGRAM_TOKEN"].strip()
    r = requests.post(f"https://api.telegram.org/bot{token}/{metodo}", timeout=timeout, **kw)
    datos = r.json()
    if not datos.get("ok"):
        raise RuntimeError(f"Telegram {metodo}: {datos.get('description')}")
    return datos["result"]


def decir(cid, texto, responder_a=None, botones=None):
    datos = {"chat_id": cid, "text": texto[:4000], "disable_web_page_preview": True}
    if responder_a:
        datos["reply_to_message_id"] = responder_a
        datos["allow_sending_without_reply"] = True
    if botones:
        datos["reply_markup"] = json.dumps(botones)
    try:
        return tg("sendMessage", data=datos)
    except Exception as e:  # noqa: BLE001
        log("no se pudo escribir en Telegram:", e)
        return None


def bajar_de_telegram(file_id):
    info = tg("getFile", data={"file_id": file_id})
    token = os.environ["TELEGRAM_TOKEN"].strip()
    r = requests.get(f"https://api.telegram.org/file/bot{token}/{info['file_path']}", timeout=180)
    r.raise_for_status()
    return r.content


def _botones(pid, publicable=True, en_cola=False):
    fila = []
    if publicable:
        fila.append({"text": "✅ Publicar ya" if en_cola else "✅ Publicar", "callback_data": f"pub:{pid}"})
        if not en_cola:
            fila.append({"text": "🗓️ A la cola", "callback_data": f"col:{pid}"})
    fila.append({"text": "🗑️ Sacar de la cola" if en_cola else "🗑️ Descartar", "callback_data": f"des:{pid}"})
    return {"inline_keyboard": [fila]}


def _quitar_botones(cid, msg_id):
    try:
        tg("editMessageReplyMarkup", data={"chat_id": cid, "message_id": msg_id,
                                           "reply_markup": json.dumps({"inline_keyboard": []})})
    except Exception as e:  # noqa: BLE001
        log("no se pudieron quitar los botones:", e)


# ----------------------------------------------------------------------------- Gemini

class ErrorGemini(RuntimeError):
    pass


def _extraer_json(texto):
    texto = re.sub(r"^```(?:json)?\s*|\s*```$", "", texto.strip())
    try:
        return json.loads(texto)
    except json.JSONDecodeError:
        m = re.search(r"[\{\[].*[\}\]]", texto, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


def como_objeto(d):
    if isinstance(d, list):
        d = next((x for x in d if isinstance(x, dict)), {})
    return d if isinstance(d, dict) else {}


def gemini(prompt, sistema=None, media=None, temperatura=0.3):
    """media: lista de (mime, bytes). Devuelve el JSON de la respuesta."""
    clave = os.environ["GEMINI_API_KEY"].strip()
    partes = [{"inlineData": {"mimeType": m, "data": base64.b64encode(b).decode()}} for m, b in (media or [])]
    partes.append({"text": prompt})
    cuerpo = {"contents": [{"role": "user", "parts": partes}],
              "generationConfig": {"responseMimeType": "application/json", "temperature": temperatura}}
    if sistema:
        cuerpo["systemInstruction"] = {"parts": [{"text": sistema}]}
    preferido = os.getenv("GEMINI_MODEL", "").strip()
    modelos = ([preferido] if preferido else []) + [m for m in MODELOS if m != preferido]
    ultimo, descartados = "", set()
    for vuelta in range(2):
        if vuelta:
            time.sleep(20)
        for modelo in modelos:
            if modelo in descartados:
                continue
            try:
                r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
                                  json=cuerpo, timeout=(10, 180),
                                  headers={"x-goog-api-key": clave, "Content-Type": "application/json"})
            except requests.RequestException as e:
                ultimo = f"{modelo}: {e}"
                continue
            if r.status_code == 200:
                try:
                    partes_r = r.json()["candidates"][0]["content"]["parts"]
                    return _extraer_json("".join(p.get("text", "") for p in partes_r if not p.get("thought")))
                except (KeyError, IndexError, json.JSONDecodeError, ValueError) as e:
                    ultimo = f"respuesta inesperada de {modelo}: {e}"
                    continue
            ultimo = f"{modelo} HTTP {r.status_code}: {' '.join(r.text.split())[:200]}"
            log("  Gemini:", ultimo)
            if r.status_code in (400, 403, 404):
                descartados.add(modelo)
    raise ErrorGemini(ultimo or "Gemini no respondió")


# ----------------------------------------------------------------------------- análisis y redacción

PROMPT_VER = """Mira y escucha este video completo. Lo va a publicar Coordenada 18, un periódico digital dominicano, como reel de noticia.
Nota de Carlos (el editor), si la hay: «{nota}»

El video dura {dur} segundos. Los tiempos van en segundos desde el inicio del video.

Además de entenderlo, escoge el pedazo que mejor funciona como reel. Lo que se sabe de esta cuenta:
- El primer segundo lo decide todo: tiene que verse una cara hablando con emoción, un choque o algo raro. Una multitud de espaldas, una escena quieta, agua o humo sin personas, presentaciones, logos o gente acomodándose hacen que la gente pase de largo.
- Si es una ESCENA (incendio, inundación, edificio, selfie, algo que se entiende en segundos): el pedazo debe durar de 10 a 20 segundos.
- Si es alguien ARGUMENTANDO (una persona que habla y va llegando a una conclusión, una discusión, una canción): puede durar hasta 50 segundos, y debe terminar justo después de la frase más fuerte.
- Nunca cortes a alguien a mitad de una frase.

Responde solo con JSON:
{{"que_se_ve": "qué pasa en el video, concreto: quiénes, qué hacen, dónde",
 "que_se_dice": "lo más importante que se dice o se escucha (frases textuales cortas si son clave)",
 "busqueda": "4 a 8 palabras para buscar esta noticia en Google Noticias",
 "lugar": "ciudad y país donde pasó, si se sabe",
 "categoria": "NACIONALES" si pasó en República Dominicana (Santiago, La Vega, San Cristóbal, Higüey, etc. son de RD, salvo que se vea claro que es otro país) o es de dominicanos aquí; "INTERNACIONALES" si pasó en otro país,
 "tipo": "escena" o "argumento",
 "inicio": segundo donde debe empezar el reel (el momento más fuerte; 0 si el video ya arranca fuerte),
 "fin": segundo donde debe terminar el reel,
 "primer_cuadro": "qué se ve en el primer segundo del pedazo escogido",
 "gancho_visual": true/false (ese primer segundo muestra una cara hablando con emoción, un choque o algo raro),
 "tema": uno de "seguridad", "haiti", "indignacion", "famosos", "curiosidad", "politica_conflicto", "acto_partido", "anuncio_institucional", "tragedia", "otro",
 "video_propio_de_famoso": true/false (es un video que una persona famosa grabó y subió en sus propias redes),
 "personajes": ["figuras públicas relacionadas con la noticia, aunque no salgan en el video"],
 "sujeto_x": número de 0 a 1 (dónde está, de izquierda a derecha, la persona o lo más importante del video),
 "marca_de_agua": "TikTok", "logo de un canal o medio (cuál)" o null si el video está limpio,
 "menor_identificable": true/false (se ve la cara de un niño o niña de forma reconocible),
 "victima_sexual": true/false (se identifica a una víctima de violencia sexual o abuso),
 "contenido_grafico": true/false (sangre, cadáveres, heridas abiertas),
 "fuerte": true/false (es una noticia fuerte o de última hora)}}"""

SISTEMA_REDACCION = """Eres el equipo de redacción de Coordenada 18, un periódico digital dominicano. Escribes el título y el pie de un reel de video, en español dominicano correcto, claro y neutral, con tono de agencia de noticias.

Reglas:
- Usa solo lo que se ve y se oye en el video, la nota del editor y los titulares de prensa que te paso. No inventes nombres, cifras, fechas ni declaraciones.
- Si los titulares confirman el hecho, cuéntalo como noticia y atribuye ("informó", "según"). Si no lo confirman, preséntalo como "un video que circula en redes sociales" y usa "presuntamente" o "según se observa en el video".
- El video puede no ser de hoy: lo que importa es lo que se ve y se dice, no cuándo pasó. Solo di "hoy", "este lunes", "esta mañana", "acaba de", "en estos momentos" o "último minuto" si los titulares confirman que pasó hoy. Si no, cuéntalo sin fecha ("un ciudadano denunció…", "un video muestra…"). Nunca inventes una fecha.
- Presunción de inocencia: "presunto", "acusado de", "según la Policía". Nunca des a alguien por culpable sin condena.
- Toda acusación o crítica va atribuida a quien la dijo, entre comillas si es textual.
- Nunca identifiques a menores de edad ni a víctimas de violencia sexual. Nada de datos personales (direcciones, teléfonos, cédulas).
- No menciones a otros medios de comunicación por su nombre. No menciones a Coordenada 18.
- Sin encuestas, sin preguntas al final, sin llamados a comentar.

Título: de 8 a 18 palabras, fuerte y fiel a los hechos. Encierra entre <a> y </a> una o dos frases cortas o nombres clave (salen en amarillo).
- Empieza por lo más fuerte: el nombre que la gente reconoce, el choque o lo raro del caso.
- Di qué tiene de especial esto. Nada de títulos vacíos como "genera debate en redes" o "causa revuelo" sin decir por qué.
- Escribe como habla la gente, no como un comunicado de prensa: nada de "establecimiento comercial", "implementa", "con el objetivo de", "facilitar", "procedió a", "en el marco de".
- Ortografía perfecta: revisa cada palabra y cada tilde del título y del pie antes de responder.
Pie: de 2 a 3 párrafos cortos; el primero dice qué pasó, quién y dónde (el cuándo, solo si los titulares lo confirman). Máximo 900 caracteres.
Hashtags: 4, sin tildes ni espacios (por ejemplo #Haiti, #NayibBukele, #SucesosRD). No incluyas #Coordenada18Noticias.

Responde solo con JSON: {"titulo": "...", "pie": "párrafo 1\\n\\npárrafo 2", "hashtags": ["#...", "#...", "#...", "#..."], "confirmada": true/false}"""


def buscar_noticias(consulta, maximo=8, dias=7):
    """Titulares de Google Noticias. Con dias=None busca sin límite de fecha (para videos que no son de hoy)."""
    if not consulta:
        return []
    q = consulta + (f" when:{dias}d" if dias else "")
    url = (f"https://news.google.com/rss/search?q={quote_plus(q)}"
           "&hl=es-419&gl=DO&ceid=DO:es-419")
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        entradas = feedparser.parse(r.content).entries[:maximo]
    except Exception as e:  # noqa: BLE001
        log("  Google Noticias falló:", e)
        return []
    out = []
    for e in entradas:
        t = html.unescape(re.sub(r"<[^>]+>", "", e.get("title", "")))
        out.append(f"- {t} ({e.get('published', '')[:16]})")
    return out


def analizar(copia, nota, dur):
    with open(copia, "rb") as f:
        datos = f.read()
    return como_objeto(gemini(PROMPT_VER.format(nota=nota or "sin nota", dur=int(round(dur))),
                              media=[("video/mp4", datos)], temperatura=0.1))


def redactar(nota, analisis, titulares):
    prompt = (f"Fecha de hoy en RD: {dt.datetime.now(RD):%d/%m/%Y}\n"
              f"Nota del editor: {nota or 'sin nota'}\n\n"
              f"Lo que se ve en el video: {analisis.get('que_se_ve', '')}\n"
              f"Lo que se dice: {analisis.get('que_se_dice', '')}\n"
              f"Dónde pasó: {analisis.get('lugar') or 'no se sabe'}\n\n"
              "Titulares de prensa sobre el tema (con su fecha):\n" + ("\n".join(titulares) or "(no se encontró nada)"))
    d = como_objeto(gemini(prompt, sistema=SISTEMA_REDACCION, temperatura=0.4))
    titulo = re.sub(r"</?(?!a\b)[a-zA-Z][^>]*>", "", str(d.get("titulo", ""))).strip()
    if not titulo:
        raise RuntimeError("Gemini no dio título")
    if "<a>" not in titulo.lower():
        p = titulo.split()
        titulo = "<a>" + " ".join(p[:3]) + "</a> " + " ".join(p[3:])
    pie = str(d.get("pie", "")).strip()
    pie = "\n".join(l for l in pie.splitlines() if "ENCUESTA" not in l.upper())
    etiquetas = ["#Coordenada18Noticias"]
    for h in d.get("hashtags", []):
        h = "#" + re.sub(r"[^0-9A-Za-z]", "", sin_tildes(str(h)))
        if len(h) > 2 and h.lower() not in {e.lower() for e in etiquetas}:
            etiquetas.append(h)
    pie = re.sub(r"\n{3,}", "\n\n", pie).strip()[:900] + "\n\n" + " ".join(etiquetas[:5])  # Instagram: máx. 5
    return {"titulo": titulo, "pie": pie, "confirmada": bool(d.get("confirmada"))}


# ----------------------------------------------------------------------------- recortes de personajes

def _tokens(t):
    return [w for w in re.split(r"[^a-z0-9]+", sin_tildes(t.lower())) if len(w) >= 3]


def lista_recortes():
    if not os.path.isdir(RECORTES):
        return []
    return sorted(f for f in os.listdir(RECORTES) if f.lower().endswith(".png"))


def buscar_recorte(nombres):
    """Busca en recortes/ el PNG que corresponde a alguno de los nombres (por ejemplo «Nayib Bukele» → bukele.png)."""
    mejor, puntos = None, 0
    for f in lista_recortes():
        ft = _tokens(os.path.splitext(f)[0])
        for n in nombres:
            nt = _tokens(n)
            p = sum(1 for w in ft if w in nt)
            if p > puntos:
                mejor, puntos = f, p
    return os.path.join(RECORTES, mejor) if mejor else None


def leer_nota(nota):
    """Órdenes que Carlos puede escribir en la nota o al responder (frases cortas y claras, para no
    confundirlas con el contexto: «con Bukele», «sin recorte», «recorte a la izquierda», «internacionales»,
    «sin sirena», «con sirena»)."""
    n = " ".join(sin_tildes((nota or "").lower()).split())
    corta = len(n.split()) <= 6
    o = {}
    if re.search(r"\bsin recorte\b", n):
        o["recorte"] = "no"
    m = re.search(r"\bcon (?:el |la )?(?:recorte (?:de )?)?([a-z0-9]+(?: [a-z0-9]+){0,2})", n)
    if m and "recorte" not in o and not m.group(1).startswith(("sirena", "alerta")):
        nombre = re.split(r" (?:a|al|en|y|sin|con|de|la|el)\b", m.group(1).strip())[0].strip()
        if nombre and (corta or buscar_recorte([nombre])):
            o["con"] = nombre
    if re.search(r"(recorte|personaje)( a la| al lado)? izquierd|\ba la izquierda\b", n):
        o["lado"] = "izquierda"
    elif re.search(r"(recorte|personaje)( a la| al lado)? derech|\ba la derecha\b", n):
        o["lado"] = "derecha"
    if re.search(r"\binternacionales\b", n):
        o["categoria"] = "INTERNACIONALES"
    elif re.search(r"\bnacionales\b", n):
        o["categoria"] = "NACIONALES"
    if re.search(r"\bsin sirena\b", n):
        o["alerta"] = False
    elif re.search(r"\bcon sirena\b", n):
        o["alerta"] = True
    if re.search(r"\b(completo|entero|todo el video|sin cortar)\b", n):
        o["corte"] = "completo"
    if re.search(r"\ba la cola\b|^cola$|\bpara la cola\b", n):
        o["cola"] = True
    m = re.search(r"\bdesde (?:el )?(?:segundo |minuto )?(\d{1,2}:\d{2}|\d+)\b", n)
    if m:
        o["desde"] = _segundos(m.group(1))
    m = re.search(r"\bhasta (?:el )?(?:segundo |minuto )?(\d{1,2}:\d{2}|\d+)\b", n)
    if m:
        o["hasta"] = _segundos(m.group(1))
    return o


# ----------------------------------------------------------------------------- corte y pronóstico
# Sale del análisis de los reels de Carlos: los que pegaron duran de 14 a 51 segundos y arrancan con una cara,
# un choque o algo raro; los que fracasaron pasaban del minuto o arrancaban con una escena sin gancho.

TOPE_ESCENA, TOPE_ARGUMENTO, TOPE_REEL = 20, 50, 60


def _segundos(x):
    """12, 12.5, «12», «12s», «0:12» → segundos."""
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).strip().lower().rstrip("s").strip()
    m = re.fullmatch(r"(\d+):(\d{1,2})(?:\.\d+)?", s)
    if m:
        return float(int(m.group(1)) * 60 + int(m.group(2)))
    try:
        return float(s)
    except ValueError:
        return None


def _mmss(s):
    s = int(round(s))
    return f"{s // 60}:{s % 60:02d}"


def escoger_corte(analisis, total, ordenes=None):
    """Devuelve (inicio, largo, tipo). Escena: hasta 20 s; alguien argumentando: hasta 50 s; nunca más de 60
    (salvo que Carlos pida «completo»)."""
    o = ordenes or {}
    tipo = "argumento" if str(analisis.get("tipo", "")).lower().startswith("arg") else "escena"
    if o.get("corte") == "completo":
        return 0.0, round(min(total, P.MAX_SEG), 1), tipo
    tope = TOPE_ARGUMENTO if tipo == "argumento" else TOPE_ESCENA
    ini = o.get("desde")
    if ini is None:
        ini = _segundos(analisis.get("inicio"))
    fin = o.get("hasta")
    if fin is None:
        fin = _segundos(analisis.get("fin"))
    if ini is None or ini < 0 or ini > total - 3:
        ini = 0.0
    if fin is None or fin <= ini + 3:
        fin = total
    largo = min(fin, total) - ini
    if largo > tope:
        largo = min(largo, TOPE_REEL) if o.get("hasta") is not None else tope
    if largo < 6:
        largo = min(total - ini, tope)
    return round(ini, 1), round(largo, 1), tipo


TEMAS = {
    "seguridad": (2, "Tema de seguridad: es lo que más seguidores te trae."),
    "haiti": (2, "Tema de Haití: de lo que más seguidores te trae."),
    "indignacion": (2, "Gente indignada: es lo que más se comenta y te trae seguidores."),
    "famosos": (2, "Famosos: da alcance y me gusta, pero pocos seguidores."),
    "curiosidad": (2, "Curiosidad: se comparte y dura días, pero da pocos seguidores."),
    "politica_conflicto": (0, "Política con pleito: suele rendir normal."),
    "acto_partido": (-2, "Acto de partido: solo le interesa a la gente de ese partido (tu reel de Danilo en Higüey "
                         "llegó a 435 personas)."),
    "anuncio_institucional": (-2, "Anuncio de una institución sin conflicto (tu reel de la Policía y los QR llegó "
                                  "a 1,290 personas)."),
    "tragedia": (-1, "Desgracia: la gente no la comparte (el incendio y el aguacero: 0 compartidos)."),
}


def pronostico(analisis, largo, tipo):
    """Dice si el reel pinta para pegar o no, con las razones, según lo que funcionó y fracasó en la cuenta."""
    puntos, razones = 0, []
    tema = str(analisis.get("tema") or "otro").lower()
    p, razon = TEMAS.get(tema, (0, ""))
    puntos += p
    if razon:
        razones.append(razon)
    cuadro = str(analisis.get("primer_cuadro") or "").strip().rstrip(".")
    if analisis.get("gancho_visual"):
        puntos += 1
        razones.append(f"Arranca con gancho{': ' + cuadro if cuadro else ''}.")
    else:
        puntos -= 2
        razones.append(f"El primer segundo no engancha{': ' + cuadro if cuadro else ''}. "
                       "Si hay un momento con una cara hablando o algo más fuerte, responde «desde 0:12» con ese segundo.")
    if analisis.get("video_propio_de_famoso"):
        puntos -= 1
        razones.append("Es un video que esa persona subió en sus redes: Instagram suele enseñar el original antes "
                       "que las copias (te pasó con el de Eduardo Yáñez).")
    if largo > TOPE_REEL:
        puntos -= 1
        razones.append("Dura más de un minuto: tus reels de más de un minuto no los ve nadie hasta el final.")
    nivel = "🔥 Pinta para pegar" if puntos >= 3 else ("👍 Pinta normal" if puntos >= 1 else "🧊 Pinta flojo")
    return nivel, razones


# ----------------------------------------------------------------------------- reel

def _mb(n):
    return n / 1024 / 1024


def armar(pid_dir, original, titulo, categoria, alerta, recorte, lado, foco_x, inicio=0.0, largo=None):
    salida = os.path.join(pid_dir, "reel.mp4")
    ruta, dur = P.armar_reel(original, titulo, categoria, alerta, salida, recorte, lado, foco_x, carpeta=pid_dir,
                             inicio=inicio, largo=largo)
    return ruta, dur


def aviso_corte(inicio, largo, total):
    if inicio < 0.5 and largo >= total - 0.5:
        return None
    return (f"✂️ Lo dejé en {int(round(largo))} segundos (de {_mmss(inicio)} a {_mmss(inicio + largo)}), el pedazo "
            f"más fuerte de {_mmss(total)}. Si lo quieres completo, responde «completo»; para otro pedazo, "
            "«desde 0:12» o «hasta 0:40».")


URL = re.compile(r"https?://[^\s<>\"']+")


def bajar_enlace(url, carpeta):
    """Baja el video de un enlace (TikTok, Instagram, Facebook, X, YouTube…) con yt-dlp. Devuelve la ruta."""
    os.makedirs(carpeta, exist_ok=True)
    plantilla = os.path.join(carpeta, "original.%(ext)s")
    cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-warnings", "--quiet", "--no-progress",
           "-S", "res:1080,ext:mp4:m4a", "-f", "bv*+ba/b", "--merge-output-format", "mp4",
           "--max-filesize", "400M", "-o", plantilla, url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise RuntimeError("tardó demasiado bajándolo") from None
    hechos = [f for f in os.listdir(carpeta) if f.startswith("original.") and not f.endswith((".part", ".ytdl"))]
    if r.returncode != 0 or not hechos:
        error = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError(error[-1][:200] if error else "no se encontró video en ese enlace")
    return os.path.join(carpeta, sorted(hechos)[0])


def mandar_reel(cid, ruta, dur, pie, titulo, avisos, publicable, responder_a=None, pron=None, en_cola=False):
    with open(ruta, "rb") as f:
        datos = {"chat_id": cid, "caption": pie[:1024], "supports_streaming": "true",
                 "width": P.W, "height": P.H, "duration": int(dur)}
        if responder_a:
            datos["reply_to_message_id"] = responder_a
            datos["allow_sending_without_reply"] = True
        enviado = tg("sendVideo", data=datos, files={"video": ("coordenada18.mp4", f, "video/mp4")}, timeout=300)
    pid = str(enviado["message_id"])
    tg("editMessageReplyMarkup", data={"chat_id": cid, "message_id": enviado["message_id"],
                                       "reply_markup": json.dumps(_botones(pid, publicable, en_cola))})
    texto = "🗞️ " + re.sub(r"</?a>", "", titulo, flags=re.I)
    if pron:
        texto += f"\n\n{pron[0]}\n" + "\n".join(f"• {r}" for r in pron[1])
    if avisos:
        texto += "\n\n" + "\n".join(avisos)
    if publicable and not en_cola:
        texto += (f"\n\n🗓️ «A la cola» = sale solo en el próximo turno libre ({cola.lista_turnos()}), "
                  "aunque no estés conectado.")
    texto += ("\n\n✏️ Si quieres cambiar algo, responde a este video: el título nuevo (entre *asteriscos* lo "
              "amarillo), «completo», «desde 0:12», «hasta 0:40», «sin recorte», «con Bukele», «internacionales» "
              "o «sin sirena».")
    decir(cid, texto, responder_a=enviado["message_id"])
    return pid, enviado["video"]["file_id"]


def procesar_video(cid, msg):
    v = msg.get("video") or msg.get("document") or {}
    tam = v.get("file_size", 0)
    if tam > MAX_MB_TELEGRAM * 1024 * 1024:
        decir(cid, f"⚠️ Ese video pesa {_mb(tam):.0f} MB y Telegram no deja a los bots bajar más de "
                   f"{MAX_MB_TELEGRAM} MB. Mándame mejor el enlace del video (TikTok, Instagram, Facebook o X) "
                   "y lo bajo yo, o mándalo como video normal (no como archivo) para que Telegram lo comprima.",
              msg["message_id"])
        return
    nota = (msg.get("caption") or "").strip()
    decir(cid, "🎬 Recibido. Lo estoy viendo y editando; en unos minutos te llega el reel.", msg["message_id"])
    carpeta = os.path.join(TRABAJO, str(msg["message_id"]))
    os.makedirs(carpeta, exist_ok=True)
    original = os.path.join(carpeta, "original.mp4")
    with open(original, "wb") as f:
        f.write(bajar_de_telegram(v["file_id"]))
    editar(cid, msg, carpeta, original, nota, {"original": v["file_id"]})


def procesar_enlace(cid, msg, url, nota):
    decir(cid, "🔗 Recibido. Lo estoy bajando y editando; en unos minutos te llega el reel.", msg["message_id"])
    carpeta = os.path.join(TRABAJO, str(msg["message_id"]))
    try:
        original = bajar_enlace(url, carpeta)
    except Exception as e:  # noqa: BLE001
        log("  no se pudo bajar el enlace:", e)
        decir(cid, "⚠️ No pude bajar el video de ese enlace (algunas cuentas o páginas no lo dejan, sobre todo "
                   "Instagram). Bájalo y mándamelo como video, y lo edito igual.", msg["message_id"])
        shutil.rmtree(carpeta, ignore_errors=True)
        return
    editar(cid, msg, carpeta, original, nota, {"url": url})


def editar(cid, msg, carpeta, original, nota, fuente):
    info = P.info_video(original)
    log(f"  video: {info['w']}x{info['h']}, {info['dur']:.0f} s")
    copia = P.copia_para_analizar(original, os.path.join(carpeta, "analisis.mp4"))
    analisis = analizar(copia, nota, min(info["dur"], P.MAX_SEG))
    log("  análisis:", json.dumps(analisis, ensure_ascii=False)[:600])
    titulares = buscar_noticias(analisis.get("busqueda", ""))
    if not titulares:  # puede ser un video de hace días o semanas: se busca sin límite de fecha
        titulares = buscar_noticias(analisis.get("busqueda", ""), dias=None)
    texto = redactar(nota, analisis, titulares)
    ordenes = leer_nota(nota)
    total = min(info["dur"] or P.MAX_SEG, P.MAX_SEG)
    inicio, largo, tipo = escoger_corte(analisis, total, ordenes)
    pron = pronostico(analisis, largo, tipo)

    categoria = ordenes.get("categoria") or ("INTERNACIONALES" if str(analisis.get("categoria", "")).upper()
                                             .startswith("INTER") else "NACIONALES")
    alerta = ordenes.get("alerta", bool(analisis.get("fuerte")))
    try:
        foco = min(1.0, max(0.0, float(analisis.get("sujeto_x", 0.5))))
    except (TypeError, ValueError):
        foco = 0.5
    recorte = None
    personajes = [str(x) for x in (analisis.get("personajes") or [])]
    if ordenes.get("recorte") != "no":
        recorte = buscar_recorte(([ordenes["con"]] if ordenes.get("con") else []) + personajes)
    lado = ordenes.get("lado") or ("izquierda" if foco >= 0.5 else "derecha")

    avisos, publicable = [], True
    if analisis.get("menor_identificable"):
        publicable = False
        avisos.append("⛔ Se ve la cara de un menor de forma reconocible (Ley 136-03): no se puede publicar así. "
                      "Busca otra versión del video o una con la cara difuminada.")
    if analisis.get("victima_sexual"):
        publicable = False
        avisos.append("⛔ Se identifica a una víctima de violencia sexual o abuso: no se puede publicar.")
    if analisis.get("contenido_grafico"):
        avisos.append("⚠️ Tiene sangre o contenido gráfico: Instagram puede limitarlo o ponerle aviso.")
    if analisis.get("marca_de_agua"):
        avisos.append(f"⚠️ Trae marca de agua ({analisis['marca_de_agua']}). Instagram recomienda menos los videos "
                      "con marcas de agua: si puedes, busca una versión limpia.")
    if not texto["confirmada"]:
        avisos.append("ℹ️ No encontré esta noticia en medios: el texto la presenta como un video que circula en redes.")
    if ordenes.get("con") and not recorte:
        avisos.append(f"ℹ️ No tengo recorte de «{ordenes['con']}». Mándame el PNG como archivo con el pie "
                      f"«recorte {ordenes['con']}».")
    elif not recorte and personajes and ordenes.get("recorte") != "no":
        avisos.append(f"ℹ️ No tengo recorte de {', '.join(personajes[:2])}. Si quieres ponerlo, mándame el PNG "
                      "como archivo con el pie «recorte Nombre».")
    corte = aviso_corte(inicio, largo, total)
    if corte:
        avisos.append(corte)
    if info["dur"] > P.MAX_SEG:
        avisos.append(f"ℹ️ El video original duraba {info['dur'] / 60:.1f} minutos; solo miré los primeros 3.")

    ruta, dur = armar(carpeta, original, texto["titulo"], categoria, alerta, recorte, lado, foco, inicio, largo)
    pid, file_id = mandar_reel(cid, ruta, dur, texto["pie"], texto["titulo"], avisos, publicable,
                               responder_a=msg["message_id"], pron=pron)
    pend = _leer_json(PENDIENTES, {})
    pend[pid] = {"estado": "listo" if publicable else "bloqueado", "fecha": dt.datetime.now(RD).isoformat(timespec="seconds"),
                 "video": file_id, **fuente, "pie": texto["pie"], "titulo": texto["titulo"],
                 "categoria": categoria, "alerta": alerta, "recorte": os.path.basename(recorte) if recorte else None,
                 "lado": lado, "foco": foco, "nota": nota, "dur": dur, "inicio": inicio, "largo": largo, "tipo": tipo}
    _guardar_json(PENDIENTES, _recortar_pendientes(pend))
    shutil.rmtree(carpeta, ignore_errors=True)
    if ordenes.get("cola") and publicable:
        encolar(cid, pid, int(pid))


def _recortar_pendientes(pend, maximo=60):
    """Guarda solo los últimos (el archivo vive en el repositorio). Los que están en la cola no se borran."""
    claves = sorted((k for k in pend if pend[k].get("estado") != "cola"), key=lambda k: pend[k].get("fecha", ""))
    for k in claves[:-maximo]:
        pend.pop(k, None)
    return pend


def _titulo_de_carlos(texto):
    t = " ".join(texto.split())
    t = re.sub(r"\*([^*]+)\*", r"<a>\1</a>", t)
    return t


def cambiar(cid, msg, pid):
    pend = _leer_json(PENDIENTES, {})
    p = pend.get(pid)
    if not p or p["estado"] not in ("listo", "bloqueado", "cola"):
        decir(cid, "Ese reel ya no se puede cambiar (ya se publicó o se descartó).", msg["message_id"])
        return
    texto = (msg.get("text") or "").strip()
    ordenes = leer_nota(texto) if len(texto.split()) <= 6 else {}
    solo_ordenes = bool(ordenes)
    titulo = p["titulo"] if solo_ordenes else _titulo_de_carlos(texto)
    recorte = os.path.join(RECORTES, p["recorte"]) if p.get("recorte") else None
    if ordenes.get("recorte") == "no":
        recorte = None
    elif ordenes.get("con"):
        recorte = buscar_recorte([ordenes["con"]]) or recorte
        if not buscar_recorte([ordenes["con"]]):
            decir(cid, f"ℹ️ No tengo recorte de «{ordenes['con']}». Mándame el PNG como archivo con el pie "
                       f"«recorte {ordenes['con']}».", msg["message_id"])
    lado = ordenes.get("lado") or p["lado"]
    categoria = ordenes.get("categoria") or p["categoria"]
    alerta = ordenes.get("alerta", p["alerta"])
    decir(cid, "🔁 Lo estoy rehaciendo…", msg["message_id"])
    carpeta = os.path.join(TRABAJO, f"r{msg['message_id']}")
    os.makedirs(carpeta, exist_ok=True)
    if p.get("url"):
        original = bajar_enlace(p["url"], carpeta)
    else:
        original = os.path.join(carpeta, "original.mp4")
        with open(original, "wb") as f:
            f.write(bajar_de_telegram(p["original"]))
    total = min(P.info_video(original)["dur"] or P.MAX_SEG, P.MAX_SEG)
    inicio, largo = p.get("inicio", 0.0), p.get("largo")
    avisos = []
    if any(k in ordenes for k in ("corte", "desde", "hasta")):
        antes = {"tipo": p.get("tipo", "escena"), "inicio": inicio,
                 "fin": inicio + (largo or total)}
        inicio, largo, _ = escoger_corte(antes, total, ordenes)
        corte = aviso_corte(inicio, largo, total)
        avisos = [corte] if corte else [f"✂️ Completo: {_mmss(largo)}."]
    ruta, dur = armar(carpeta, original, titulo, categoria, alerta, recorte, lado, p.get("foco", 0.5), inicio, largo)
    nuevo, file_id = mandar_reel(cid, ruta, dur, p["pie"], titulo, avisos, p["estado"] in ("listo", "cola"),
                                 responder_a=msg["message_id"], en_cola=p["estado"] == "cola")
    _quitar_botones(cid, int(pid))
    estado_antes = p["estado"]
    pend[nuevo] = {**p, "estado": estado_antes,
                   "fecha": dt.datetime.now(RD).isoformat(timespec="seconds"), "video": file_id, "titulo": titulo,
                   "categoria": categoria, "alerta": alerta, "recorte": os.path.basename(recorte) if recorte else None,
                   "lado": lado, "dur": dur, "inicio": inicio, "largo": largo}
    pend[pid]["estado"] = "reemplazado"
    _guardar_json(PENDIENTES, _recortar_pendientes(pend))
    shutil.rmtree(carpeta, ignore_errors=True)


def guardar_recorte(cid, msg):
    doc = msg["document"]
    nombre = re.sub(r"^\s*recorte\s*", "", msg.get("caption", ""), flags=re.I).strip()
    if not nombre:
        decir(cid, "Ponle de pie «recorte Nombre Apellido» para saber de quién es.", msg["message_id"])
        return
    datos = bajar_de_telegram(doc["file_id"])
    from io import BytesIO
    from PIL import Image
    img = Image.open(BytesIO(datos))
    if img.mode in ("P", "LA", "PA") or "transparency" in img.info:
        img = img.convert("RGBA")
    if img.mode != "RGBA" or img.getextrema()[-1][0] == 255:
        decir(cid, "⚠️ Ese PNG no tiene el fondo transparente. Quítale el fondo (en Canva: «Quitar fondo») y "
                   "mándamelo otra vez como archivo.", msg["message_id"])
        return
    os.makedirs(RECORTES, exist_ok=True)
    archivo = "-".join(_tokens(nombre)) + ".png"
    img.convert("RGBA").save(os.path.join(RECORTES, archivo))
    decir(cid, f"✅ Guardé el recorte de {nombre}. Lo pondré solo cuando la noticia sea de esa persona "
               f"(o si escribes «con {nombre.split()[-1]}»).", msg["message_id"])


# ----------------------------------------------------------------------------- publicación

def graph(metodo, ruta, params=None, files=None):
    p = dict(params or {})
    p["access_token"] = os.environ["META_PAGE_TOKEN"].strip()
    if metodo == "GET":
        r = requests.get(f"{GRAPH}/{ruta}", params=p, timeout=60)
    else:
        r = requests.post(f"{GRAPH}/{ruta}", data=p, files=files, timeout=180)
    try:
        datos = r.json()
    except ValueError:
        raise RuntimeError(f"Meta respondió HTTP {r.status_code}") from None
    if isinstance(datos, dict) and "error" in datos:
        e = datos["error"]
        raise RuntimeError(f"Meta: {e.get('message')} (código {e.get('code')})")
    return datos


def _rupload(url, datos):
    token = os.environ["META_PAGE_TOKEN"].strip()
    r = requests.post(url, data=datos, timeout=600, headers={
        "Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(datos)),
        "Content-Type": "application/octet-stream"})
    try:
        res = r.json()
    except ValueError:
        res = {}
    if r.status_code != 200 or (isinstance(res, dict) and "error" in res):
        detalle = res.get("error", {}).get("message") if isinstance(res, dict) and "error" in res else r.text[:200]
        raise RuntimeError(f"Meta no recibió el video: {detalle}")


def publicar_facebook_reel(video, texto, portada=None):
    ini = graph("POST", f"{META_PAGE_ID}/video_reels", params={"upload_phase": "start"})
    vid = ini["video_id"]
    _rupload(ini.get("upload_url") or f"https://rupload.facebook.com/video-upload/v27.0/{vid}", video)
    graph("POST", f"{META_PAGE_ID}/video_reels", params={
        "upload_phase": "finish", "video_id": vid, "video_state": "PUBLISHED", "description": texto})
    if portada:
        for _ in range(4):
            try:
                graph("POST", f"{vid}/thumbnails", params={"is_preferred": "true"},
                      files={"source": ("portada.jpg", portada, "image/jpeg")})
                break
            except Exception:  # noqa: BLE001  (puede estar procesándose todavía)
                time.sleep(15)
    return f"https://www.facebook.com/reel/{vid}"


def publicar_instagram_reel(video, texto, portada_ms=1000):
    c = graph("POST", f"{META_IG_ID}/media", params={
        "media_type": "REELS", "upload_type": "resumable", "caption": texto, "share_to_feed": "true",
        "thumb_offset": str(int(portada_ms))})
    cont = c["id"]
    _rupload(c.get("uri") or f"https://rupload.facebook.com/ig-api-upload/v27.0/{cont}", video)
    for _ in range(40):
        estado = graph("GET", cont, params={"fields": "status_code"}).get("status_code")
        if estado == "FINISHED":
            break
        if estado in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram no aceptó el video ({estado})")
        time.sleep(10)
    else:
        raise RuntimeError("Instagram tardó demasiado procesando el video")
    media = graph("POST", f"{META_IG_ID}/media_publish", params={"creation_id": cont})["id"]
    try:
        return graph("GET", media, params={"fields": "permalink"}).get("permalink") or "https://www.instagram.com/coordenada18/"
    except RuntimeError:
        return "https://www.instagram.com/coordenada18/"


def zernio(metodo, ruta, **kw):
    r = requests.request(metodo, f"{ZERNIO}/{ruta}", timeout=180,
                         headers={"Authorization": f"Bearer {os.environ['ZERNIO_API_KEY'].strip()}"}, **kw)
    try:
        datos = r.json()
    except ValueError:
        datos = {}
    if r.status_code >= 400:
        msg = datos.get("error") or datos.get("message") if isinstance(datos, dict) else None
        raise RuntimeError(f"Zernio HTTP {r.status_code}: {msg or r.text[:200]}")
    return datos


def _buscar(dato, clave):
    if isinstance(dato, dict):
        if dato.get(clave):
            return dato[clave]
        dato = list(dato.values())
    if isinstance(dato, list):
        for x in dato:
            v = _buscar(x, clave)
            if v:
                return v
    return None


def publicar_tiktok(video, texto, titulo):
    d = zernio("GET", "accounts", params={"platform": "tiktok"})
    cuentas = d.get("accounts", []) if isinstance(d, dict) else d
    cuentas = [c for c in cuentas or [] if isinstance(c, dict)]
    if not cuentas:
        raise RuntimeError("no hay cuenta de TikTok conectada en Zernio")
    cuenta = cuentas[0].get("_id") or cuentas[0].get("id") or cuentas[0].get("accountId")
    p = zernio("POST", "media/presign", json={"filename": "coordenada18.mp4", "contentType": "video/mp4",
                                              "size": len(video)})
    r = requests.put(p["uploadUrl"], data=video, headers={"Content-Type": "video/mp4"}, timeout=600)
    r.raise_for_status()
    titulo = re.sub(r"</?a>", "", titulo, flags=re.I)
    d = zernio("POST", "posts", json={
        "content": texto[:2200],
        "mediaItems": [{"type": "video", "url": p["publicUrl"]}],
        "platforms": [{"platform": "tiktok", "accountId": cuenta}],
        "tiktokSettings": {"privacy_level": "PUBLIC_TO_EVERYONE", "allow_comment": True, "allow_duet": False,
                           "allow_stitch": False, "content_preview_confirmed": True, "express_consent_given": True},
        "publishNow": True,
    })
    post_id = _buscar(d, "_id") or _buscar(d, "id")
    for _ in range(8):
        enlace = _buscar(d, "platformPostUrl")
        if enlace:
            return enlace
        if str(_buscar(d, "status") or "").lower() in ("failed", "error"):
            raise RuntimeError(str(_buscar(d, "errorMessage") or "TikTok lo rechazó")[:250])
        if not post_id:
            break
        time.sleep(15)
        d = zernio("GET", f"posts/{post_id}")
    return "enviado (TikTok lo está procesando)"


def portada_de(video_bytes, carpeta):
    os.makedirs(carpeta, exist_ok=True)
    v, img = os.path.join(carpeta, "v.mp4"), os.path.join(carpeta, "portada.jpg")
    with open(v, "wb") as f:
        f.write(video_bytes)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "1", "-i", v, "-frames:v", "1", "-q:v", "2", img],
                   timeout=60)
    if os.path.exists(img):
        with open(img, "rb") as f:
            return f.read()
    return None


NO_SE_PUEDE = {"publicado": "Ese reel ya se publicó.", "publicando": "Ese reel ya se está publicando.",
               "descartado": "Ese reel se descartó.",
               "reemplazado": "Ese reel se cambió por uno nuevo; usa el más reciente.",
               "bloqueado": "Ese reel no se puede publicar (mira el aviso).",
               "cola": "Ese reel ya está en la cola."}


def publicar(cid, pid, msg_id, desde_cola=False):
    pend = _leer_json(PENDIENTES, {})
    p = pend.get(pid)
    if not p:
        decir(cid, "No encuentro ese reel (es muy viejo). Mándame el video otra vez.", msg_id)
        return False
    antes = p["estado"]
    if antes not in ("listo", "cola"):
        decir(cid, NO_SE_PUEDE.get(antes, "No se puede publicar."), msg_id)
        return False
    p["estado"] = "publicando"
    _guardar_json(PENDIENTES, pend)
    _quitar_botones(cid, int(pid))
    if not desde_cola:
        decir(cid, "⏳ Publicando…", msg_id)
    video = bajar_de_telegram(p["video"])
    portada = portada_de(video, os.path.join(TRABAJO, f"p{pid}"))
    lineas, salio = [], False
    for nombre, fn in [("Facebook", lambda: publicar_facebook_reel(video, p["pie"], portada)),
                       ("Instagram", lambda: publicar_instagram_reel(video, p["pie"]))]:
        try:
            lineas.append(f"🎬 Reel en {nombre}: {fn()}")
            salio = True
        except Exception as e:  # noqa: BLE001
            log(f"  {nombre} falló: {e}")
            lineas.append(f"⚠️ {nombre} no salió: {str(e)[:250]}")
    if os.getenv("ZERNIO_API_KEY", "").strip():
        try:
            lineas.append(f"🎵 Video en TikTok: {publicar_tiktok(video, p['pie'], p['titulo'])}")
            salio = True
        except Exception as e:  # noqa: BLE001
            log(f"  TikTok falló: {e}")
            lineas.append(f"⚠️ TikTok no salió: {str(e)[:250]}")
    pend = _leer_json(PENDIENTES, {})
    pend[pid]["estado"] = "publicado" if salio else antes  # si no salió nada, vuelve a donde estaba
    _guardar_json(PENDIENTES, pend)
    if not salio:
        tg("editMessageReplyMarkup", data={"chat_id": cid, "message_id": int(pid),
                                           "reply_markup": json.dumps(_botones(pid, en_cola=antes == "cola"))})
        lineas.append("Se queda en la cola para el próximo turno." if antes == "cola"
                      else "Puedes volver a tocar Publicar.")
    if desde_cola:
        lineas.insert(0, "🗓️ Salió de la cola:" if salio else "🗓️ Le tocaba salir de la cola, pero no se pudo:")
    decir(cid, "\n".join(lineas), msg_id)
    shutil.rmtree(os.path.join(TRABAJO, f"p{pid}"), ignore_errors=True)
    return salio


def descartar(cid, pid, msg_id):
    pend = _leer_json(PENDIENTES, {})
    estaba = pend.get(pid, {}).get("estado")
    if estaba in ("listo", "bloqueado", "cola"):
        pend[pid]["estado"] = "descartado"
        _guardar_json(PENDIENTES, pend)
    _quitar_botones(cid, int(pid))
    decir(cid, "🗑️ Lo saqué de la cola y lo descarté." if estaba == "cola" else "🗑️ Descartado.", msg_id)


# ----------------------------------------------------------------------------- cola

def encolar(cid, pid, msg_id):
    """Pone el reel en la cola: sale solo en el próximo turno libre, aunque Carlos no esté conectado."""
    pend = _leer_json(PENDIENTES, {})
    p = pend.get(pid)
    if not p or p["estado"] != "listo":
        decir(cid, NO_SE_PUEDE.get(p["estado"] if p else "", "Ese reel no se puede poner en la cola."), msg_id)
        return
    p["estado"] = "cola"
    p["cola_desde"] = dt.datetime.now(RD).isoformat(timespec="seconds")
    _guardar_json(PENDIENTES, pend)
    tg("editMessageReplyMarkup", data={"chat_id": cid, "message_id": int(pid),
                                       "reply_markup": json.dumps(_botones(pid, en_cola=True))})
    fila = cola.en_cola(pend)
    sale = cola.proximos_turnos(fila.index(pid) + 1)[-1]
    decir(cid, f"🗓️ En la cola. Sale {cola.cuando(sale)}. Tienes {len(fila)} en la cola "
               f"(sale uno a las {cola.lista_turnos()}).", msg_id)


def ver_cola(cid):
    pend = _leer_json(PENDIENTES, {})
    fila = cola.en_cola(pend)
    if not fila:
        decir(cid, f"🗓️ La cola está vacía. Cuando te encuentres videos buenos (no tienen que ser de hoy), "
                   f"mándamelos y toca «🗓️ A la cola». Salen uno a las {cola.lista_turnos()}.")
        return
    turnos = cola.proximos_turnos(len(fila))
    lineas = [f"• {cola.cuando(t)}: {re.sub(r'</?a>', '', pend[k]['titulo'], flags=re.I)[:90]}"
              for k, t in zip(fila, turnos)]
    decir(cid, f"🗓️ {len(fila)} en la cola:\n" + "\n".join(lineas))


def publicar_cola(cid):
    """Si ya llegó un turno, publica el reel más viejo de la cola."""
    pend = _leer_json(PENDIENTES, {})
    turno, pid = cola.toca(pend)
    if not pid:
        return
    log(f"turno de la cola ({turno:%H:%M}): sale el reel {pid}")
    cola.guardar_estado({**cola.leer_estado(), "ultimo_turno": turno.isoformat()})
    publicar(cid, pid, int(pid), desde_cola=True)
    quedan = len(cola.en_cola(_leer_json(PENDIENTES, {})))
    if quedan == 0:
        decir(cid, "🗓️ La cola se quedó vacía. Cuando puedas, mándame más videos (no tienen que ser de hoy) "
                   "y tócales «🗓️ A la cola».")
    elif quedan <= 2:
        decir(cid, f"🗓️ {'Queda' if quedan == 1 else 'Quedan'} {quedan} en la cola: alcanza{'' if quedan == 1 else 'n'} hasta "
                   f"{cola.cuando(cola.proximos_turnos(quedan)[-1])}. Cuando puedas, mándame más.")


# ----------------------------------------------------------------------------- ronda

AYUDA = ("👋 Soy el editor de reels de Coordenada 18.\n\n"
         "• Mándame un video (como video, no como archivo) o el enlace de TikTok, Instagram, Facebook o X. "
         "Yo escojo el pedazo más fuerte, lo pongo en tu plantilla, escribo el título, el pie y los hashtags, y "
         "te digo si pinta para pegar. Tú tocas ✅ Publicar y sale en Instagram, Facebook y TikTok.\n"
         "• Si quieres, escribe junto al video el contexto o una orden: «con Bukele», «sin recorte», "
         "«internacionales», «sin sirena», «completo».\n"
         "• Para cambiar algo, responde al reel: el título nuevo (entre *asteriscos* lo amarillo), «completo», "
         "«desde 0:12» o «hasta 0:40».\n"
         f"• 🗓️ «A la cola»: el reel sale solo en el próximo turno ({cola.lista_turnos()}), aunque no estés "
         "conectado. Sirven videos que no son de hoy (el texto no dice «hoy» ni «último minuto»). "
         "Si escribes «a la cola» junto al video, se va directo a la cola. /cola: ver lo que falta por salir.\n"
         "• Para guardar un personaje: mándame su PNG sin fondo COMO ARCHIVO con el pie «recorte Nombre Apellido».\n"
         "• /recortes: ver los personajes que tengo.")


def manejar(u, cid_ok):
    if "callback_query" in u:
        q = u["callback_query"]
        cid = q["message"]["chat"]["id"]
        try:
            tg("answerCallbackQuery", data={"callback_query_id": q["id"]})
        except Exception:  # noqa: BLE001
            pass
        if str(cid) != cid_ok:
            return
        accion, _, pid = q.get("data", "").partition(":")
        if accion == "pub":
            publicar(cid, pid, q["message"]["message_id"])
        elif accion == "col":
            encolar(cid, pid, q["message"]["message_id"])
        elif accion == "des":
            descartar(cid, pid, q["message"]["message_id"])
        return
    msg = u.get("message")
    if not msg:
        return
    cid = msg["chat"]["id"]
    if not cid_ok:
        decir(cid, f"Tu número de chat es {cid}. Ponlo en GitHub como secreto TELEGRAM_CHAT_ID para que "
                   "el bot solo te obedezca a ti.")
        return
    if str(cid) != cid_ok:
        decir(cid, "Este bot es privado.")
        return
    texto = (msg.get("text") or "").strip()
    doc = msg.get("document") or {}
    mime = doc.get("mime_type", "")
    if msg.get("video") or mime.startswith("video/"):
        procesar_video(cid, msg)
    elif doc and (mime in ("image/png", "image/webp")) and (msg.get("caption") or "").lower().startswith("recorte"):
        guardar_recorte(cid, msg)
    elif msg.get("photo") and (msg.get("caption") or "").lower().startswith("recorte"):
        decir(cid, "Para que no pierda el fondo transparente, mándamelo como ARCHIVO (📎 → Archivo), no como foto.",
              msg["message_id"])
    elif texto.startswith("/cola"):
        ver_cola(cid)
    elif texto.startswith("/recortes"):
        r = lista_recortes()
        decir(cid, "Personajes guardados:\n" + ("\n".join(f"• {os.path.splitext(x)[0].replace('-', ' ')}" for x in r)
                                                 if r else "(ninguno todavía)"))
    elif msg.get("reply_to_message") and texto and str(msg["reply_to_message"]["message_id"]) in _leer_json(PENDIENTES, {}):
        cambiar(cid, msg, str(msg["reply_to_message"]["message_id"]))
    elif URL.search(texto):
        url = URL.search(texto).group(0).rstrip(".,;)")
        procesar_enlace(cid, msg, url, URL.sub(" ", texto).strip())
    elif msg.get("reply_to_message") and texto:
        decir(cid, "Responde directamente al video del reel que quieres cambiar.", msg["message_id"])
    else:
        decir(cid, AYUDA)


def main():
    os.makedirs(ESTADO, exist_ok=True)
    inicio = time.time()
    try:
        offset = int(open(OFFSET).read().strip() or 0)
    except (FileNotFoundError, ValueError):
        offset = 0
    cid_ok = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    updates = tg("getUpdates", data={"offset": offset + 1, "timeout": 0,
                                     "allowed_updates": json.dumps(["message", "callback_query"])})
    log(f"{len(updates)} mensaje(s) nuevo(s)")
    for u in updates:
        if time.time() - inicio > LIMITE_SEGUNDOS:
            log("se acabó el tiempo; lo demás queda para la próxima vuelta")
            break
        try:
            manejar(u, cid_ok)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            cid = (u.get("message") or u.get("callback_query", {}).get("message") or {}).get("chat", {}).get("id")
            if cid and str(cid) == cid_ok:
                decir(cid, f"⚠️ Algo falló: {str(e)[:300]}")
        with open(OFFSET, "w") as f:
            f.write(str(u["update_id"]))
    if cid_ok and time.time() - inicio < LIMITE_SEGUNDOS + 120:
        try:
            publicar_cola(cid_ok)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            decir(cid_ok, f"⚠️ Falló la publicación de la cola: {str(e)[:300]}")
    shutil.rmtree(TRABAJO, ignore_errors=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
