"""Turnos de la cola de reels del editor.

Solo usa la biblioteca estándar de Python, porque también lo usa revisar.py antes de instalar nada.
Los reels que Carlos pone «A la cola» salen solos, uno por turno. Turnos por defecto (hora de RD):
7:30 am, 12:30 pm y 7:30 pm. Se cambian con la variable COLA_HORAS (por ejemplo "07:30,12:30,19:30").
"""
import datetime as dt
import json
import os

RD = dt.timezone(dt.timedelta(hours=-4))
TURNOS_DEFECTO = "07:30,12:30,19:30"
VENTANA = dt.timedelta(hours=2)  # si GitHub se atrasa más que esto, ese turno se salta (para no publicar de madrugada)
AQUI = os.path.dirname(os.path.abspath(__file__))
ARCHIVO = os.path.join(AQUI, "estado", "cola.json")
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def turnos():
    out = []
    for t in (os.getenv("COLA_HORAS", "").strip() or TURNOS_DEFECTO).replace(";", ",").split(","):
        try:
            h, m = t.strip().split(":")
            if 0 <= int(h) < 24 and 0 <= int(m) < 60:
                out.append((int(h), int(m)))
        except ValueError:
            pass
    return sorted(set(out)) or [(7, 30), (12, 30), (19, 30)]


def ahora_rd():
    return dt.datetime.now(RD)


def ultimo_turno(ahora=None):
    """El turno más reciente que ya llegó (de hoy o de ayer)."""
    ahora = (ahora or ahora_rd()).astimezone(RD)
    for dias in (0, 1):
        d = ahora.date() - dt.timedelta(days=dias)
        for h, m in reversed(turnos()):
            t = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=RD)
            if t <= ahora:
                return t
    return None


def proximos_turnos(n, ahora=None):
    ahora = (ahora or ahora_rd()).astimezone(RD)
    out, d = [], ahora.date()
    while len(out) < n:
        for h, m in turnos():
            t = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=RD)
            if t > ahora and len(out) < n:
                out.append(t)
        d += dt.timedelta(days=1)
    return out


def en_cola(pend):
    """Los reels en la cola, del más viejo al más nuevo."""
    return sorted((k for k, v in pend.items() if v.get("estado") == "cola"),
                  key=lambda k: pend[k].get("cola_desde", ""))


def leer_estado():
    try:
        with open(ARCHIVO, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def guardar_estado(datos):
    os.makedirs(os.path.dirname(ARCHIVO), exist_ok=True)
    with open(ARCHIVO, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=1)


def toca(pend, ahora=None):
    """Si ya llegó un turno que no se ha usado, devuelve (turno, pid del reel que sale); si no, (None, None).
    Solo cuentan los reels que se pusieron en la cola antes de ese turno."""
    ahora = (ahora or ahora_rd()).astimezone(RD)
    t = ultimo_turno(ahora)
    if not t or ahora - t > VENTANA:
        return None, None
    usado = leer_estado().get("ultimo_turno")
    if usado and dt.datetime.fromisoformat(usado) >= t:
        return None, None
    for pid in en_cola(pend):
        try:
            desde = dt.datetime.fromisoformat(pend[pid].get("cola_desde", ""))
        except ValueError:
            continue
        if desde <= t:
            return t, pid
    return None, None


def _hora(h, m):
    return f"{h % 12 or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def lista_turnos():
    """«7:30 am, 12:30 pm y 7:30 pm»."""
    t = [_hora(h, m) for h, m in turnos()]
    return t[0] if len(t) == 1 else ", ".join(t[:-1]) + " y " + t[-1]


def cuando(t, ahora=None):
    """«hoy a las 7:30 pm», «mañana a las 7:30 am», «el sábado a las 12:30 pm»."""
    ahora = (ahora or ahora_rd()).astimezone(RD)
    t = t.astimezone(RD)
    dias = (t.date() - ahora.date()).days
    dia = "hoy" if dias == 0 else "mañana" if dias == 1 else f"el {DIAS[t.weekday()]}"
    return f"{dia} a las {_hora(t.hour, t.minute)}"
