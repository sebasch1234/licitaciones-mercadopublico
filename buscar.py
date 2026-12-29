"""Busca en Mercado Público las licitaciones activas que calzan con el perfil de Seba.

Corre en GitHub Actions. Lee el ticket de la API desde la variable de entorno TICKET_MP
(guardada como secreto del repositorio) y nunca lo escribe en los resultados.
Genera resultados.md (para leer), resultados.json (para máquinas) y vistos.json (historial).
Para cada resultado guarda además el texto de su ficha pública en bases/<código>/ficha.txt y un
resumen de lo que pide en resultados.json (los adjuntos del portal piden CAPTCHA y no se intentan).
"""
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.mercadopublico.cl/servicios/v1/publico/licitaciones.json"
TICKET = os.environ.get("TICKET_MP", "").strip()
MAX_DETALLES = 200          # tope de fichas a consultar por corrida
PAUSA = 1.2                 # segundos entre consultas, para no saturar la API
CHILE = timezone(timedelta(hours=-3))

# ---------------------------------------------------------------- criterios
# Calce ALTO: el núcleo del trabajo de Seba (procesos, documentación, control de gestión).
ALTO = [
    r"levantamiento de procesos?", r"\bprocesos\b", r"procedimientos?", r"manual(es)? de",
    r"gestion documental", r"normativa", r"reglamento", r"repositorio",
    r"organizacional", r"modelo de gestion", r"rediseno", r"mapa de procesos", r"\bbpm",
    r"iso 9001", r"sistema de gestion de (la )?calidad",
    r"control de gestion", r"metas de (gestion|desempeno)", r"cumplimiento (de )?(la )?gestion",
    r"compromisos de gestion", r"\bpmg\b", r"mejoramiento de la gestion",
    r"validacion tecnica", r"fortalecimiento de la gestion", r"diagnostico (institucional|organizacional)",
    r"gestion por procesos", r"mejora de procesos", r"estructura organizacional",
]
# Calce MEDIO: trabajos que un ingeniero civil industrial generalista puede hacer.
MEDIO = [
    r"inventario", r"activos? fijos?", r"plan estrategico", r"planificacion estrategica",
    r"auditoria (a|de) (la )?gestion", r"auditoria (externa )?operativa", r"evaluacion de (metas|desempeno|gestion)",
    r"diagnostico", r"estudio de (costos|demanda|mercado|tarifas?)", r"asesoria (tecnica )?administrativa",
    r"consultoria", r"asesoria",
]
# Se descarta si el nombre o la descripción apunta a otra cosa.
EXCLUIR = [
    r"\bobras?\b", r"construccion", r"suministro", r"adquisicion", r"compra de", r"arriendo",
    r"mecanica de suelos?", r"topograf", r"arquitect", r"ingenieria de detalle", r"diseno de ingenieria",
    r"pavimenta", r"\baseo\b", r"limpieza", r"vigilancia", r"seguridad privada", r"guardias",
    r"alimentacion", r"transporte de", r"combustible", r"mantencion", r"mantenimiento", r"reparacion",
    r"medic", r"clinic", r"examen", r"insumos?", r"farmac", r"quirurg", r"endovascular", r"endoscop",
    r"dialisis", r"laboratorio", r"software", r"licencias?", r"plataforma", r"sistema informatico",
    r"capacitacion", r"\bcursos?\b", r"talleres?", r"inspeccion tecnica", r"\bito\b",
    r"hidrogeolog", r"ambiental", r"plan regulador", r"riesgo de desastres", r"prevencion de riesgos",
    r"juridic", r"abogad", r"legal", r"cobranza", r"publicidad", r"difusion", r"evento",
    r"asesoria a la inspeccion fiscal", r"inspeccion fiscal", r"vialidad", r"puente", r"camino",
    r"agua potable", r"aguas lluvias", r"alcantarillado", r"electric", r"pladeco", r"plan de desarrollo comunal",
    r"pacientes", r"radiolog", r"litiasis", r"colangio", r"personal para", r"sistemas? electronicos?",
    r"zonificacion", r"tarifari", r"tuberculosis", r"bovin", r"ingenier(o|ia) (civil|constructor)",
    r"comunicacion", r"marketing", r"propiedad intelectual", r"oficinas", r"edificio", r"conservacion",
    r"\bvias\b", r"revisor independiente", r"conectividad", r"explotacion sexual", r"programas? especializados?",
    r"\barq\b", r"disenos", r"reposicion", r"servidor", r"expediente tecnico", r"iniciativas? de inversion", r"contable",
    r"cardiopat", r"histopatolog", r"tumoral",
]
# Seguimiento especial: el SLEP de Chiloé revocó su levantamiento de procesos (1393093-126-LE26).
VIGILAR_PREFIJOS = {"1393093-": "SLEP Chiloé (revocó su levantamiento de procesos en nov-2026)"}


def norm(texto):
    texto = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def coincide(patrones, texto):
    return [p for p in patrones if re.search(p, texto)]


# ---------------------------------------------------------------- criterios de Seba (pestaña «Qué busco»)
CRITERIOS = {"interesan": [], "descartar": [], "regiones": [], "monto_min": 0}


def cargar_criterios(ruta="criterios.json"):
    """Lee lo que Seba escribió en la app. Si falta o está malo, se usan solo los criterios base."""
    try:
        with open(ruta, encoding="utf-8") as fh:
            c = json.load(fh)
        for k in ("interesan", "descartar", "regiones"):
            v = c.get(k)
            CRITERIOS[k] = [norm(str(x)).strip() for x in v if norm(str(x)).strip()] if isinstance(v, list) else []
        CRITERIOS["monto_min"] = max(0, float(c.get("monto_min") or 0))
    except FileNotFoundError:
        pass
    except (ValueError, TypeError, AttributeError) as e:
        print(f"criterios.json no se pudo leer ({type(e).__name__}); uso los criterios base")


def tiene_palabra(palabras, texto):
    """Palabra o frase completa, sin distinguir tildes ni plural simple."""
    return any(re.search(r"\b" + re.escape(p) + r"(s|es)?\b", texto) for p in palabras)


def pasa_filtros(d):
    """Región y monto mínimo. Si el organismo no informa el dato, la licitación se conserva."""
    region = norm(d.get("region"))
    if CRITERIOS["regiones"] and region and not any(r in region for r in CRITERIOS["regiones"]):
        return False
    monto = d.get("monto") or ""
    if CRITERIOS["monto_min"] and monto.startswith("$"):
        if int(re.sub(r"\D", "", monto) or 0) < CRITERIOS["monto_min"]:
            return False
    return True


def valor_uf(anterior=None):
    """UF del día desde mindicador.cl. Si no responde, conserva el último valor conocido."""
    try:
        req = urllib.request.Request("https://mindicador.cl/api/uf", headers={"User-Agent": "buscador-licitaciones-seba/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            serie = json.loads(r.read().decode("utf-8"))["serie"]
        hoy = datetime.now(CHILE).strftime("%Y-%m-%d")
        fecha_uf, valor = max((x["fecha"][:10], float(x["valor"])) for x in serie if x["fecha"][:10] <= hoy)
        if 30000 < valor < 100000:
            return {"valor": valor, "fecha": fecha_uf}
        print("UF fuera de rango; conservo la anterior")
    except Exception as e:  # la UF nunca debe detener la búsqueda
        print(f"No pude leer la UF: {type(e).__name__}")
    return anterior


def clasificar(nombre, descripcion=""):
    """Devuelve 'alto', 'medio' o None según el nombre y, si existe, la descripción."""
    n = norm(nombre)
    todo = n + " " + norm(descripcion)
    # lo que Seba escribe en la app manda sobre los criterios base
    if tiene_palabra(CRITERIOS["descartar"], n):
        return None
    if tiene_palabra(CRITERIOS["interesan"], n):
        return "alto"
    if coincide(EXCLUIR, n):
        return None
    if re.search(r"sistema (de )?gestion documental", n):
        return "medio"  # suele ser compra de software; queda visible pero abajo
    if coincide(ALTO, n):
        return "alto"
    if coincide(MEDIO, n):
        # con descripción, sube a alto si el detalle habla del núcleo del trabajo
        if descripcion and coincide(ALTO, todo) and not coincide(EXCLUIR, todo):
            return "alto"
        return "medio"
    return None


# ---------------------------------------------------------------- API
def pedir(params, intentos=4):
    params = dict(params, ticket=TICKET)
    url = API + "?" + urllib.parse.urlencode(params)
    ultimo = None
    for i in range(intentos):
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                return json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError) as e:
            ultimo = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"La API no respondió ({params.get('estado') or params.get('codigo')}): {type(ultimo).__name__}")


def fecha(valor):
    if not valor:
        return ""
    try:
        return datetime.fromisoformat(valor[:19]).strftime("%d-%m-%Y %H:%M")
    except ValueError:
        return valor


def pesos(valor):
    if valor in (None, "", 0):
        return "No informado"
    try:
        return "$" + f"{float(valor):,.0f}".replace(",", ".")
    except (TypeError, ValueError):
        return str(valor)


def detalle(codigo):
    datos = pedir({"codigo": codigo})
    lista = datos.get("Listado") or []
    if not lista:
        return {}
    d = lista[0]
    comp = d.get("Comprador") or {}
    f = d.get("Fechas") or {}
    monto = d.get("MontoEstimado") if d.get("VisibilidadMonto") in (1, "1", True) else None
    return {
        "descripcion": (d.get("Descripcion") or "").strip(),
        "organismo": (comp.get("NombreOrganismo") or "").strip(),
        "unidad": (comp.get("NombreUnidad") or "").strip(),
        "region": (comp.get("RegionUnidad") or "").strip(),
        "monto": pesos(monto),
        "tipo": d.get("Tipo") or "",
        "cierre": fecha(f.get("FechaCierre") or d.get("FechaCierre")),
        "preguntas": fecha(f.get("FechaFinal")),
        "publicacion": fecha(f.get("FechaPublicacion")),
    }


# ---------------------------------------------------------------- principal
def main():
    if not TICKET:
        sys.exit("Falta el secreto TICKET_MP en el repositorio (Settings > Secrets and variables > Actions).")

    cargar_criterios()
    ahora = datetime.now(CHILE)
    try:
        with open("resultados.json", encoding="utf-8") as fh:
            uf_anterior = json.load(fh).get("uf")
    except (OSError, ValueError):
        uf_anterior = None
    uf = valor_uf(uf_anterior)
    activas = pedir({"estado": "activas"})
    listado = activas.get("Listado") or []
    print(f"Licitaciones activas: {len(listado)}")

    try:
        with open("vistos.json", encoding="utf-8") as fh:
            vistos = json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        vistos = {}
    primera_vez = not vistos

    candidatas, vigiladas = [], []
    for item in listado:
        codigo = item.get("CodigoExterno", "")
        nombre = item.get("Nombre", "")
        for prefijo, motivo in VIGILAR_PREFIJOS.items():
            if codigo.startswith(prefijo):
                vigiladas.append({"codigo": codigo, "nombre": nombre, "motivo": motivo})
        nivel = clasificar(nombre)
        if nivel:
            candidatas.append({"codigo": codigo, "nombre": nombre, "nivel": nivel})

    # primero las de calce alto, para que el tope no deje fuera las mejores
    candidatas.sort(key=lambda c: c["nivel"] != "alto")
    resultados = []
    for c in candidatas[:MAX_DETALLES]:
        time.sleep(PAUSA)
        try:
            d = detalle(c["codigo"])
        except RuntimeError as e:
            print(e)
            d = {}
        if d:
            nivel = clasificar(c["nombre"], d.get("descripcion", ""))
            c["nivel"] = nivel or c["nivel"]
            if not pasa_filtros(d):
                continue
        c.update(d)
        c["nueva"] = (not primera_vez) and c["codigo"] not in vistos
        c["url"] = ("https://www.mercadopublico.cl/Procurement/Modules/RFB/DetailsAcquisition.aspx?idlicitacion="
                    + c["codigo"])
        resultados.append(c)

    for c in resultados:
        vistos.setdefault(c["codigo"], ahora.strftime("%Y-%m-%d"))

    orden = {"alto": 0, "medio": 1}
    def clave(c):
        try:
            cierre = datetime.strptime(c.get("cierre", ""), "%d-%m-%Y %H:%M")
        except ValueError:
            cierre = datetime.max
        return (orden.get(c["nivel"], 2), cierre)
    resultados.sort(key=clave)

    leer_fichas(resultados)
    escribir_md(resultados, vigiladas, len(listado), len(candidatas), ahora)
    with open("resultados.json", "w", encoding="utf-8") as fh:
        json.dump({"actualizado": ahora.isoformat(), "activas_revisadas": len(listado), "uf": uf,
                   "resultados": resultados, "vigiladas": vigiladas}, fh, ensure_ascii=False, indent=1)
    with open("vistos.json", "w", encoding="utf-8") as fh:
        json.dump(vistos, fh, ensure_ascii=False, indent=0, sort_keys=True)
    print(f"Candidatas por nombre: {len(candidatas)} · en resultados: {len(resultados)}")


def celda(texto):
    return (texto or "").replace("|", "/").replace("\n", " ").strip()


def escribir_md(resultados, vigiladas, total, candidatas, ahora):
    nuevas = [r for r in resultados if r.get("nueva")]
    lineas = [
        "# Licitaciones de Mercado Público que calzan con Seba",
        "",
        f"Actualizado: {ahora.strftime('%d-%m-%Y %H:%M')} (hora de Chile).",
        f"Revisadas: {total} licitaciones activas, todas, vía la API oficial. "
        f"Candidatas por nombre: {candidatas}. En esta lista: {len(resultados)}. Nuevas desde la corrida anterior: {len(nuevas)}.",
        "",
        "Calce alto = levantamiento de procesos, manuales, gestión documental, control y validación de metas de gestión, "
        "modelos de gestión y diagnósticos organizacionales. Calce medio = otros trabajos para un ingeniero civil industrial "
        "generalista (inventarios, planes estratégicos, auditorías operativas, asesorías de gestión). "
        "El filtro es automático: revisa siempre la ficha antes de decidir.",
        "",
    ]
    if vigiladas:
        lineas += ["## Seguimiento especial", ""]
        for v in vigiladas:
            lineas.append(f"- {v['motivo']}: {v['codigo']} · {celda(v['nombre'])}")
        lineas.append("")
    for nivel, titulo in (("alto", "Calce alto"), ("medio", "Calce medio")):
        grupo = [r for r in resultados if r["nivel"] == nivel]
        lineas += [f"## {titulo} ({len(grupo)})", ""]
        if not grupo:
            lineas += ["Ninguna por ahora.", ""]
            continue
        lineas += ["| Nueva | Código | Nombre | Institución | Región | Monto | Fin de preguntas | Cierre |",
                   "|---|---|---|---|---|---|---|---|"]
        for r in grupo:
            lineas.append("| {} | [{}]({}) | {} | {} | {} | {} | {} | {} |".format(
                "NUEVA" if r.get("nueva") else "", r["codigo"], r["url"], celda(r["nombre"]),
                celda(r.get("organismo")), celda(r.get("region")), r.get("monto", ""),
                r.get("preguntas", ""), r.get("cierre", "")))
        lineas.append("")
    with open("resultados.md", "w", encoding="utf-8") as fh:
        fh.write("\n".join(lineas))


def leer_fichas(resultados):
    """Agrega a cada resultado el resumen de su ficha pública (lo que pide la licitación)."""
    import subprocess
    import ficha
    for r in resultados:
        try:
            r["ficha"] = ficha.leer_ficha(r["codigo"])
        except Exception as e:  # una ficha que falla no detiene la corrida
            r["ficha_error"] = f"{type(e).__name__}: {str(e)[:150]}"
    subprocess.run(["git", "add", "bases"], check=False)
    # si alguien subió cambios mientras corría, nos ponemos al día para que el push no falle
    subprocess.run(["git", "pull", "--ff-only", "--quiet"], check=False)


if __name__ == "__main__":
    main()
# Búsqueda pedida desde la app: 2026-12-29T13:31:43.176Z
