"""Descarga desde Mercado Público las bases y adjuntos públicos de una licitación.

Usa los mismos botones que una persona en la ficha pública:
  1. «Descarga bases»: postback con __EVENTTARGET=descargar_pdf_baseFirmada (PDF de las bases).
  2. Adjuntos ingresados por el comprador: página ViewAttachmentLC.aspx (o ViewAttachment.aspx en
     fichas antiguas), un botón «Ver» por archivo.
  3. Antecedentes para incluir en la oferta: páginas VerAntecedentes.aspx.
Guarda además el texto de la ficha (requisitos, criterios, plazos, montos, contactos).
Pide los archivos de a uno, con pausas, nunca usa «Descargar seleccionados» y se detiene si el
portal muestra un CAPTCHA o "Acceso denegado" en lugar de los archivos. No usa ninguna clave.
"""
import html
import http.cookiejar
import os
import re
import time
import urllib.parse
import urllib.request

HOST = "https://www.mercadopublico.cl"
FICHA = HOST + "/Procurement/Modules/RFB/DetailsAcquisition.aspx?idlicitacion={}"
AGENTE = "Mozilla/5.0 (compatible; buscador-licitaciones-seba/1.0; bases publicas)"
PAUSA = 3
MAX_ARCHIVOS = 25
MAX_BYTES = 40 * 1024 * 1024
EXTENSIONES = {"pdf", "doc", "docx", "xls", "xlsx", "zip", "rar", "odt", "ods", "rtf", "txt", "jpg", "png"}


class Bloqueo(Exception):
    pass


class Sesion:
    def __init__(self):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.op.addheaders = [("User-Agent", AGENTE), ("Accept-Language", "es-CL,es;q=0.9")]
        self.ultima = 0.0

    def pedir(self, url, datos=None, referer=None):
        espera = PAUSA - (time.time() - self.ultima)
        if espera > 0:
            time.sleep(espera)
        req = urllib.request.Request(url, data=urllib.parse.urlencode(datos).encode() if datos else None)
        if referer:
            req.add_header("Referer", referer)
        try:
            with self.op.open(req, timeout=60) as r:
                cuerpo = r.read(MAX_BYTES + 1)
                cabeceras, final = dict(r.headers), r.geturl()
        finally:
            self.ultima = time.time()
        return cuerpo, cabeceras, final


def _bloqueo(cuerpo):
    """Devuelve el motivo si la respuesta es una página de bloqueo (y no trae archivos)."""
    if cuerpo[:4] == b"%PDF":
        return None
    texto = cuerpo[:300000].decode("utf-8", "ignore").lower()
    if "acceso denegado" in texto or "robot.png" in texto:
        return "el portal respondió Acceso denegado"
    if "captcha" in texto:
        return "el portal pidió CAPTCHA"
    return None


def _ocultos(pagina):
    campos = {}
    for tag in re.findall(r"<input[^>]*>", pagina, re.I):
        if re.search(r'type\s*=\s*["\']hidden["\']', tag, re.I):
            n = re.search(r'name\s*=\s*["\']([^"\']+)["\']', tag)
            v = re.search(r'value\s*=\s*["\']([^"\']*)["\']', tag)
            if n:
                campos[n.group(1)] = html.unescape(v.group(1)) if v else ""
    return campos


def _accion(pagina, url):
    m = re.search(r'<form[^>]*action\s*=\s*["\']([^"\']+)["\']', pagina, re.I)
    return urllib.parse.urljoin(url, html.unescape(m.group(1))) if m else url


def _limpiar(texto):
    t = html.unescape(texto)
    for a, b in (("\\/", "/"), ("\\u0026", "&"), ("\\u003f", "?"), ("\\u003d", "=")):
        t = t.replace(a, b)
    return t


def _url_adjuntos(pagina):
    t = _limpiar(pagina)
    candidatos = re.findall(r"(?:/Procurement/Modules/Attachment/|\.\./Attachment/)?ViewAttachment(?:LC)?\.aspx\?[^'\"\s<>)]+", t, re.I)
    if not candidatos:
        return None
    lc = [c for c in candidatos if "viewattachmentlc" in c.lower()]
    c = (lc or candidatos)[0]
    nombre = c[c.lower().index("viewattachment"):]
    return HOST + "/Procurement/Modules/Attachment/" + nombre


def _urls_antecedentes(pagina):
    t = _limpiar(pagina)
    vistas, salida = set(), []
    for m in re.findall(r"[^'\"\s<>]*VerAntecedentes\.aspx\?[^'\"\s<>)]+", t, re.I):
        nombre = m[m.lower().index("verantecedentes"):]
        url = HOST + "/Procurement/Modules/Attachment/" + nombre
        if url not in vistas:
            vistas.add(url)
            salida.append(url)
    return salida


def _filas(pagina):
    """Devuelve [(nombre_archivo, nombre_boton)] de una grilla de adjuntos."""
    filas = {}
    for m in re.finditer(r'id="[^"]*(?:DWNL_grdId|grdAttachment)_(ctl\d+)_(?:File|grdLblFileName|grdLblSourceFileName)"[^>]*>([^<]+)<', pagina):
        filas.setdefault(m.group(1), {})["nombre"] = html.unescape(m.group(2)).strip()
    for m in re.finditer(r'name="((?:[\w-]+\$)*(?:DWNL\$grdId|grdAttachment)\$(ctl\d+)\$(?:search|grdIbtnView))"', pagina):
        filas.setdefault(m.group(2), {})["boton"] = m.group(1)
    salida = []
    for ctl, f in filas.items():
        if f.get("boton"):
            salida.append((f.get("nombre") or f"archivo_{ctl}", f["boton"]))
    return salida


def _nombre_seguro(nombre):
    nombre = re.sub(r"[^\w.\- ]", "_", nombre).strip() or "archivo"
    return nombre[:120]


def _guardar(destino, nombre, cuerpo, cabeceras):
    disp = cabeceras.get("Content-Disposition", "")
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disp)
    if m:
        nombre = urllib.parse.unquote(m.group(1))
    ruta = os.path.join(destino, _nombre_seguro(nombre))
    with open(ruta, "wb") as fh:
        fh.write(cuerpo)
    return ruta


def texto_ficha(pagina):
    """Convierte el HTML de la ficha en texto legible (sin scripts ni estilos)."""
    t = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", pagina)
    t = re.sub(r'(?is)<input[^>]*type="hidden"[^>]*>', " ", t)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d|table)>", "\n", t)
    t = re.sub(r"(?i)</t[dh]>", " | ", t)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    lineas = []
    for l in t.splitlines():
        l = re.sub(r"[ \t\xa0]+", " ", l).strip(" |")
        if l and (not lineas or lineas[-1] != l):
            lineas.append(l)
    return "\n".join(lineas)


def descargar(codigo, carpeta="bases", adjuntos=False):
    """Descarga bases y adjuntos de una licitación. Devuelve un resumen."""
    resumen = {"codigo": codigo, "archivos": [], "avisos": []}
    destino = os.path.join(carpeta, codigo)
    os.makedirs(destino, exist_ok=True)
    s = Sesion()
    url_ficha = FICHA.format(codigo)
    try:
        cuerpo, _, final = s.pedir(url_ficha)
        if _bloqueo(cuerpo) and FICHA.format(codigo).split("?")[0] not in final:
            raise Bloqueo(_bloqueo(cuerpo))
        ficha = cuerpo.decode("utf-8", "replace")
        resumen["ficha_bytes"] = len(cuerpo)
        if codigo.upper() not in ficha.upper():
            resumen["avisos"].append("la ficha no muestra el código de la licitación")
            return resumen
        texto = texto_ficha(ficha)
        with open(os.path.join(destino, "ficha.txt"), "w", encoding="utf-8") as fh:
            fh.write(texto)
        resumen["ficha_txt"] = os.path.join(destino, "ficha.txt")
        resumen["correos"] = sorted(set(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", texto)))

        # 1. «Descarga bases»
        if "descargar_pdf_baseFirmada" in ficha:
            datos = dict(_ocultos(ficha), __EVENTTARGET="descargar_pdf_baseFirmada", __EVENTARGUMENT="")
            c, h, _ = s.pedir(_accion(ficha, final), datos, referer=final)
            if c[:4] == b"%PDF":
                ruta = _guardar(destino, f"Bases_{codigo}.pdf", c, {})
                resumen["archivos"].append({"origen": "bases", "archivo": ruta, "bytes": len(c)})
            else:
                resumen["avisos"].append(f"el botón «Descarga bases» no devolvió un PDF ({h.get('Content-Type','')}, {len(c)} bytes)")
        else:
            resumen["avisos"].append("la ficha no tiene botón «Descarga bases» (las bases deben venir como adjunto)")

        # 2 y 3. Adjuntos del comprador y antecedentes para la oferta
        if not adjuntos:
            resumen["avisos"].append("adjuntos no solicitados: el portal los protege con CAPTCHA")
            return resumen
        paginas = []
        url_adj = _url_adjuntos(ficha)
        if url_adj:
            paginas.append(("adjunto", url_adj))
        paginas += [("antecedente", u) for u in _urls_antecedentes(ficha)[:10]]
        if not paginas:
            resumen["avisos"].append("no se encontraron páginas de adjuntos en la ficha")
        for origen, url in paginas:
            c, _, url_pag = s.pedir(url, referer=final)
            pagina = c.decode("utf-8", "replace")
            filas = _filas(pagina)
            resumen.setdefault("paginas", []).append({"origen": origen, "bytes": len(c), "filas": len(filas),
                                                      "menciona_captcha": "captcha" in pagina.lower()})
            if not filas and _bloqueo(c):
                raise Bloqueo(_bloqueo(c))
            if not filas:
                resumen["avisos"].append(f"{origen}: página sin archivos ({len(c)} bytes)")
                continue
            for nombre, boton in filas:
                if len(resumen["archivos"]) >= MAX_ARCHIVOS:
                    resumen["avisos"].append("se alcanzó el máximo de archivos por licitación")
                    break
                ext = nombre.rsplit(".", 1)[-1].lower() if "." in nombre else ""
                if ext and ext not in EXTENSIONES:
                    resumen["avisos"].append(f"omitido por formato: {nombre}")
                    continue
                datos = dict(_ocultos(pagina), **{boton + ".x": "8", boton + ".y": "8"})
                ca, ha, _ = s.pedir(_accion(pagina, url_pag), datos, referer=url_pag)
                if "html" in ha.get("Content-Type", "").lower() and _bloqueo(ca):
                    raise Bloqueo(_bloqueo(ca) + f" al abrir «{nombre}»")
                if "html" in ha.get("Content-Type", "").lower() and ca[:4] != b"%PDF":
                    resumen["avisos"].append(f"{origen}: «{nombre}» devolvió una página, no un archivo")
                    continue
                ruta = _guardar(destino, nombre, ca, ha)
                resumen["archivos"].append({"origen": origen, "archivo": ruta, "bytes": len(ca)})
    except Bloqueo as e:
        resumen["avisos"].append(f"detenido: {e}")
    except Exception as e:
        resumen["avisos"].append(f"error: {type(e).__name__}: {str(e)[:200]}")
    return resumen
