"""Resumen de lo que pide una licitación, a partir de su ficha pública en Mercado Público.

La ficha se lee sin adjuntos (no pide CAPTCHA). Guarda bases/<código>/ficha.txt y devuelve
campos simples: fechas, monto, duración, criterios de evaluación, requisitos y contacto.
"""
import os
import re

from bases import FICHA, Sesion, texto_ficha

SECCIONES = ["Características de la licitación", "Organismo demandante", "Etapas y plazos",
             "Antecedentes para incluir en la oferta", "Requisitos para contratar al proveedor adjudicado",
             "Criterios de evaluación", "Montos y duración del contrato", "Garantías requeridas",
             "Requerimientos técnicos y otras cláusulas", "Demandas ante el Tribunal de Contratación Pública"]


def _secciones(texto):
    """Corta el texto de la ficha en sus secciones numeradas (se salta el índice)."""
    lineas = texto.splitlines()
    marcas = []
    for i, l in enumerate(lineas):
        m = re.match(r"^(\d{1,2})\. (.+)$", l)
        if m and m.group(2).strip() in SECCIONES:
            marcas.append((i, m.group(2).strip()))
    # el índice repite los títulos seguidos; nos quedamos con la última aparición de cada uno
    ultima = {}
    for i, t in marcas:
        ultima[t] = i
    orden = sorted((i, t) for t, i in ultima.items())
    out = {}
    for k, (i, t) in enumerate(orden):
        fin = orden[k + 1][0] if k + 1 < len(orden) else len(lineas)
        cuerpo = [l for l in lineas[i + 1:fin] if l not in ("Subir",)]
        out[t] = cuerpo
    return out


def _valor(lineas, etiqueta):
    for i, l in enumerate(lineas):
        if l.rstrip(":").strip().lower() == etiqueta.lower().rstrip(":"):
            for v in lineas[i + 1:i + 3]:
                if v.strip():
                    return v.strip()
        if l.lower().startswith(etiqueta.lower()) and ":" in l and l.split(":", 1)[1].strip():
            return l.split(":", 1)[1].strip()
    return ""


def _bloque(lineas, etiqueta, maximo=1500):
    """Texto de varias líneas que sigue a una etiqueta, hasta la siguiente etiqueta ('Algo:')."""
    for i, l in enumerate(lineas):
        if l.rstrip(":").strip().lower() == etiqueta.lower():
            out = []
            for v in lineas[i + 1:]:
                if re.match(r"^[A-ZÁÉÍÓÚÑ][^:]{2,60}:$", v):
                    break
                out.append(v)
            return " ".join(out).strip()[:maximo]
    return ""


def resumen_ficha(texto):
    """Extrae de la ficha pública lo que pide la licitación, en campos simples."""
    sec = _secciones(texto)
    car = sec.get("Características de la licitación", [])
    eta = sec.get("Etapas y plazos", [])
    req = sec.get("Requisitos para contratar al proveedor adjudicado", [])
    cri = sec.get("Criterios de evaluación", [])
    mon = sec.get("Montos y duración del contrato", [])
    gar = sec.get("Garantías requeridas", [])
    ant = sec.get("Antecedentes para incluir en la oferta", [])

    criterios, actual = [], None
    for l in cri:
        if re.fullmatch(r"\d{1,2}", l):
            actual = {"nombre": "", "peso": "", "detalle": ""}
            continue
        if actual is None:
            continue
        if re.fullmatch(r"\d{1,3}(?:[.,]\d+)?\s?%", l):
            actual["peso"] = l.replace(" ", "")
            criterios.append(actual)
            actual = None
        elif not actual["nombre"]:
            actual["nombre"] = l
        elif len(actual["detalle"]) < 700:
            actual["detalle"] = (actual["detalle"] + " " + l).strip()[:700]

    monto = _valor(mon, "Monto Total Estimado")
    if re.fullmatch(r"\d+", monto or ""):
        monto = "$" + f"{int(monto):,}".replace(",", ".")
    garantias = " ".join(gar)[:600] or "No informado"
    docs_pn, en_pn = [], False
    for l in req:
        if l == "Documentos persona natural":
            en_pn = True
            continue
        if en_pn and l.startswith("Persona jurídica"):
            break
        if en_pn and l.startswith("- "):
            docs_pn.append(l[2:][:200])
    antecedentes = [l for l in ant if not re.fullmatch(r"\d+\.-", l) and not l.startswith("Adicionalmente")]
    return {
        "descripcion": _bloque(car, "Descripción") or _valor(car, "Descripción"),
        "tipo": _valor(car, "Tipo de licitación"),
        "etapas": _valor(car, "Etapas del proceso de apertura"),
        "fechas": {
            "publicacion": _valor(eta, "Fecha de Publicación"),
            "fin_preguntas": _valor(eta, "Fecha final de preguntas"),
            "respuestas": _valor(eta, "Fecha de publicación de respuestas"),
            "cierre": _valor(eta, "Fecha de cierre de recepción de la oferta"),
            "adjudicacion": _valor(eta, "Fecha de Adjudicación"),
        },
        "persona_natural": "Persona natural" in req,
        "docs_persona_natural": docs_pn,
        "antecedentes": antecedentes[:12],
        "criterios": criterios,
        "monto": monto or "No informado",
        "estimacion": _valor(mon, "Estimación en base a"),
        "duracion": _valor(mon, "Tiempo del Contrato"),
        "pago": _valor(mon, "Plazos de pago"),
        "subcontratacion": _valor(mon, "Prohibición de subcontratación"),
        "garantias": garantias,
        "contacto": _valor(mon, "e-mail de responsable de pago"),
    }


def leer_ficha(codigo, carpeta="bases"):
    """Baja la ficha pública (sin adjuntos), guarda ficha.txt y devuelve su resumen."""
    s = Sesion()
    cuerpo, _, _ = s.pedir(FICHA.format(codigo))
    ficha = cuerpo.decode("utf-8", "replace")
    if codigo.upper() not in ficha.upper():
        raise RuntimeError("la ficha no muestra el código")
    texto = texto_ficha(ficha)
    destino = os.path.join(carpeta, codigo)
    os.makedirs(destino, exist_ok=True)
    with open(os.path.join(destino, "ficha.txt"), "w", encoding="utf-8") as fh:
        fh.write(texto)
    r = resumen_ficha(texto)
    r["bases_boton"] = "descargar_pdf_baseFirmada" in ficha
    return r
