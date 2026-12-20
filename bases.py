"""Descarga los adjuntos (bases, anexos) de una licitación de Mercado Público.

La ficha pública enlaza a una página de adjuntos (ViewAttachment.aspx?enc=...). En esa página
cada archivo se descarga con un botón de ASP.NET, así que hay que repetir el formulario
(__VIEWSTATE y compañía) con el nombre del botón. No usa ninguna clave.
"""
import html
import http.cookiejar
import os
import re
import urllib.parse
import urllib.request

FICHA = "https://www.mercadopublico.cl/Procurement/Modules/RFB/DetailsAcquisition.aspx?idlicitacion={}"
BASE = "https://www.mercadopublico.cl/Procurement/Modules/RFB/"
AGENTE = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def _abridor():
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = [("User-Agent", AGENTE), ("Accept-Language", "es-CL,es;q=0.9")]
    return op


def _leer(op, url, datos=None, referer=None):
    req = urllib.request.Request(url, data=datos)
    if referer:
        req.add_header("Referer", referer)
    if datos is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with op.open(req, timeout=60) as r:
        return r.status, dict(r.headers), r.read(), r.geturl()


def _ocultos(pagina):
    campos = {}
    for m in re.finditer(r'<input[^>]+type="hidden"[^>]*>', pagina, re.I):
        tag = m.group(0)
        n = re.search(r'name="([^"]+)"', tag)
        v = re.search(r'value="([^"]*)"', tag)
        if n:
            campos[n.group(1)] = html.unescape(v.group(1)) if v else ""
    return campos


def descargar(codigo, carpeta):
    """Devuelve un diagnóstico y deja los archivos en carpeta/codigo/."""
    diag = {"codigo": codigo, "pasos": [], "archivos": []}
    op = _abridor()
    url_ficha = FICHA.format(codigo)
    try:
        st, hd, cuerpo, final = _leer(op, url_ficha)
        pagina = cuerpo.decode("utf-8", "replace")
        diag["pasos"].append(f"ficha: HTTP {st}, {len(cuerpo)} bytes, título: "
                             + (re.search(r"<title>(.*?)</title>", pagina, re.S | re.I).group(1).strip()
                                if re.search(r"<title>", pagina, re.I) else "-"))
        m = re.search(r"(?:\.\./)?Attachment/ViewAttachment\.aspx\?enc=([^'\"&\s]+)", pagina)
        pagina_ficha, pos = pagina, (m.start() if m else 0)
        if not m:
            diag["pasos"].append("no se encontró el enlace a adjuntos en la ficha")
            diag["muestra"] = pagina[:400]
            return diag
        url_adj = urllib.parse.urljoin(BASE, "../Attachment/ViewAttachment.aspx?enc=" + m.group(1))
        # el navegador, al tocar el ícono, también envía el formulario de la ficha (postback);
        # eso deja en la sesión qué adjuntos mostrar
        datos = _ocultos(pagina_ficha)
        datos["imgAdjuntos.x"] = "10"
        datos["imgAdjuntos.y"] = "10"
        try:
            st0, _, c0, _ = _leer(op, url_ficha, urllib.parse.urlencode(datos).encode(), referer=url_ficha)
            diag["pasos"].append(f"postback ficha: HTTP {st0}, {len(c0)} bytes")
        except Exception as e:
            diag["pasos"].append(f"postback ficha falló: {type(e).__name__}: {str(e)[:120]}")
        st, hd, cuerpo, final = _leer(op, url_adj, referer=url_ficha)
        pagina = cuerpo.decode("utf-8", "replace")
        diag["pasos"].append(f"adjuntos: HTTP {st}, {len(cuerpo)} bytes, url final: {final[:120]}")
        diag["enlace_enc"] = m.group(0)[:200]
        limpio = re.sub(r'value="[^"]{80,}"', 'value="…"', pagina)
        limpio = re.sub(r"<script.*?</script>", "", limpio, flags=re.S | re.I)
        limpio = re.sub(r"<style.*?</style>", "", limpio, flags=re.S | re.I)
        diag["muestra_adjuntos"] = re.sub(r"\s+", " ", limpio)[:3500]
        contexto = pagina_ficha[max(0, pos - 300): pos + 300]
        diag["contexto_ficha"] = re.sub(r"\s+", " ", contexto)
        botones = re.findall(r'<input[^>]+type="image"[^>]+name="([^"]+)"', pagina, re.I)
        filas = re.findall(r"<tr[^>]*>(.*?)</tr>", pagina, re.S | re.I)
        nombres = []
        for f in filas:
            celdas = [re.sub(r"<[^>]+>", " ", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", f, re.S | re.I)]
            celdas = [re.sub(r"\s+", " ", html.unescape(c)) for c in celdas if c]
            if celdas and re.search(r"\.(pdf|docx?|xlsx?|zip|rar)\b", " ".join(celdas), re.I):
                nombres.append(" | ".join(celdas)[:160])
        diag["pasos"].append(f"botones de descarga: {len(botones)}; filas con archivos: {len(nombres)}")
        diag["filas"] = nombres[:20]
        ocultos = _ocultos(pagina)
        destino = os.path.join(carpeta, codigo)
        os.makedirs(destino, exist_ok=True)
        for i, boton in enumerate(botones[:15]):
            datos = dict(ocultos)
            datos[boton + ".x"] = "8"
            datos[boton + ".y"] = "8"
            st, hd, cuerpo, final = _leer(op, final, urllib.parse.urlencode(datos).encode(), referer=final)
            disp = hd.get("Content-Disposition", "")
            nombre = re.search(r'filename="?([^";]+)', disp)
            nombre = nombre.group(1) if nombre else f"adjunto_{i + 1}"
            tipo = hd.get("Content-Type", "")
            if "html" in tipo.lower():
                diag["archivos"].append({"boton": boton, "resultado": f"devolvió HTML ({len(cuerpo)} bytes), no un archivo"})
                continue
            ruta = os.path.join(destino, os.path.basename(nombre))
            with open(ruta, "wb") as fh:
                fh.write(cuerpo)
            diag["archivos"].append({"nombre": nombre, "bytes": len(cuerpo), "tipo": tipo,
                                     "es_pdf": cuerpo[:4] == b"%PDF"})
    except Exception as e:  # el diagnóstico debe llegar aunque algo falle
        diag["pasos"].append(f"error: {type(e).__name__}: {str(e)[:200]}")
    return diag
