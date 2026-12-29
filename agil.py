"""Cuenta las Compras Ágiles de los últimos meses que podrían calzar con Seba (API v2 beta de ChileCompra).

Se ejecuta desde buscar.py una sola vez por VERSION: para repetir el conteo, subir ese número.
El ticket viaja en la cabecera y nunca se escribe en los resultados ni en los mensajes.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

URL = "https://api2.mercadopublico.cl/v2/compra-agil"
SALIDA = "bases/_agil.json"
VERSION = 1
DIAS = 90
TRAMO = 30             # días por consulta
PAGINAS = 4            # máximo de páginas de 50 por palabra y tramo
TOPE_SEGUNDOS = 720
PALABRAS = [
    "consultoria", "asesoria", "levantamiento de procesos", "procesos", "procedimientos", "manual de procedimientos",
    "control de gestion", "indicadores", "diagnostico", "organizacional", "planificacion estrategica",
    "plan estrategico", "gestion documental", "reglamento", "modelo de gestion", "sistematizacion",
    "mejora continua", "gestion de calidad", "estudio", "auditoria", "inventario", "evaluacion",
    "taller", "relatoria", "servicios profesionales", "honorarios",
]


def pedir(params, ticket, limite):
    ultimo = "sin intento"
    for i in range(3):
        if time.time() > limite:
            return None, "tiempo"
        req = urllib.request.Request(URL + "?" + urllib.parse.urlencode(params),
                                     headers={"ticket": ticket, "Accept": "application/json",
                                              "User-Agent": "buscador-licitaciones-seba/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8")).get("payload") or {}, None
        except urllib.error.HTTPError as e:
            ultimo = f"HTTP {e.code}"
            if e.code in (400, 401, 403, 429):
                break
        except Exception as e:
            ultimo = type(e).__name__
        time.sleep(4 * (i + 1))
    return None, ultimo


def contar():
    ticket = os.environ.get("TICKET_MP", "").strip()
    if not ticket:
        return
    try:
        with open(SALIDA, encoding="utf-8") as fh:
            previo = json.load(fh)
        if previo.get("version") == VERSION:
            return
    except (OSError, ValueError):
        pass
    limite = time.time() + TOPE_SEGUNDOS
    ahora = datetime.now(timezone.utc).replace(microsecond=0)
    tramos = [(ahora - timedelta(days=d + TRAMO), ahora - timedelta(days=d)) for d in range(0, DIAS, TRAMO)]
    items, totales, errores = {}, {}, []

    def tarea(par):
        palabra, (desde, hasta) = par
        pagina, paginas = 1, 1
        while pagina <= min(paginas, PAGINAS):
            q = {"publicado_desde": desde.strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "publicado_hasta": hasta.strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "ordenar_por": "FechaPublicacion", "tamano_pagina": 50, "numero_pagina": pagina}
            if palabra:
                q["q"] = palabra
            datos, error = pedir(q, ticket, limite)
            if error:
                errores.append([palabra, desde.strftime("%Y-%m-%d"), pagina, error])
                return
            pag = datos.get("paginacion") or {}
            if pagina == 1:
                totales.setdefault(palabra or "(todas)", {})[desde.strftime("%Y-%m-%d")] = pag.get("total_resultados")
            for x in datos.get("items") or []:
                if not palabra and pagina > 1:
                    break
                y = items.setdefault(x.get("codigo"), {k: v for k, v in x.items()
                                                      if k not in ("links", "documentos")})
                y.setdefault("palabras", [])
                if palabra not in y["palabras"]:
                    y["palabras"].append(palabra)
            paginas = 1 if not palabra else int(pag.get("total_paginas") or 1)
            pagina += 1

    pares = [(p, t) for p in [""] + PALABRAS for t in tramos]
    with ThreadPoolExecutor(3) as ex:
        list(ex.map(tarea, pares))
    os.makedirs("bases", exist_ok=True)
    with open(SALIDA, "w", encoding="utf-8") as fh:
        json.dump({"version": VERSION, "completo": not errores, "actualizado": ahora.isoformat(), "dias": DIAS,
                   "totales": totales, "errores": errores, "items": items}, fh, ensure_ascii=False, indent=0)
    print(f"Compra Ágil: {len(items)} vistas, {len(errores)} consultas con error")
