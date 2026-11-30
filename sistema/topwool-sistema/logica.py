"""Reglas para convertir un pedido web en una fila de la planilla de pedidos."""
import re
import unicodedata

from sqlalchemy import select

import db


def _sin_tildes(t):
    return unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode()


def _num(q):
    q = float(q)
    return str(int(q)) if q.is_integer() else str(q).replace(".", ",")


def mapa_equivalencias():
    with db.Session() as s:
        eqs = list(s.scalars(select(db.Equivalencia)))
    por_id = {e.woo_id: e for e in eqs if e.woo_id}
    por_sku = {(e.sku or "").upper(): e for e in eqs if e.sku}
    return por_id, por_sku


def linea(item, por_id, por_sku):
    """Devuelve (texto, encontrado)."""
    e = por_id.get(item.get("variation_id") or -1) or por_id.get(item.get("product_id") or -1) \
        or por_sku.get((item.get("sku") or "").upper())
    q = _num(item.get("quantity", 1))
    if not e or not e.nombre_produccion:
        return f"{q} {item.get('name', '').lower()}", False
    u = (e.unidad or "un").strip()
    if u in ("k", "b"):
        return f"{q}{u} {e.nombre_produccion}", True
    return f"{q} {u} {e.nombre_produccion}", True


def unir(partes):
    if len(partes) <= 1:
        return "".join(partes)
    return ", ".join(partes[:-1]) + " y " + partes[-1]


def tipo_pago(order, aj):
    texto = _sin_tildes((order.get("payment_method", "") + " " + order.get("payment_method_title", "")).lower())
    if any(p.lower() in texto for p in db.lista(aj["pago_flow"])):
        return "flow"
    if any(_sin_tildes(p.lower()) in texto for p in db.lista(aj["pago_transferencia"])):
        return "transferencia"
    return "otro"


def empresa_sugerida(order, aj):
    """Sugerencia: si el cliente nombra una empresa en su nota se usa esa; si no, la por defecto."""
    nota = _sin_tildes((order.get("customer_note") or "").lower())
    for emp in db.lista(aj["empresas"]):
        if re.search(r"\b" + re.escape(_sin_tildes(emp.lower())) + r"\b", nota):
            return emp
    return aj["empresa_defecto"]


SI = {"1", "yes", "si", "true", "on", "factura", "checked"}


INTERNOS = ("_wc_", "wc_", "_wcpdf", "is_vat_exempt", "_order_", "_new_order", "_recorded", "_download", "_cart",
            "_shipping_hash", "_stripe", "_paypal", "_transaction", "_customer_user", "_billing_address_index",
            "_shipping_address_index", "_edit_lock", "_prices_include", "_created_via", "_date_", "_paid_date",
            "_completed_date", "_order_key", "_payment", "flow", "_flow", "woocommerce_", "_woo", "ga_tracked",
            "_ga_", "mailchimp", "_mailchimp", "_fb", "_pys", "_omnisend", "_klaviyo")
RUT_RE = re.compile(r"\b\d{1,2}\.?\d{3}\.?\d{3}-?[\dkK]\b")


def _texto_meta(v):
    """Los plugins guardan a veces {"value": "Factura", "label": ...} o listas: pasarlo a texto."""
    if isinstance(v, dict):
        return " ".join(_texto_meta(x) for x in v.values())
    if isinstance(v, (list, tuple)):
        return " ".join(_texto_meta(x) for x in v)
    return "" if v is None else str(v)


def datos_extra(order):
    """Campos extra del pedido (los del checkout), sin los internos de WooCommerce: [(clave, valor)]."""
    out = []
    for m in order.get("meta_data") or []:
        k = str(m.get("key") or "")
        if not k or k.lower().startswith(INTERNOS):
            continue
        v = _texto_meta(m.get("value")).strip()
        if v and len(v) < 300:
            out.append((k.lstrip("_"), v))
    return out


def campos_factura(aj):
    """«additional_wooccm1=Razón social, …» → {clave: etiqueta}: campos del checkout que se llenan al pedir factura."""
    out = {}
    for par in (aj or {}).get("campos_factura", "").split(","):
        if "=" in par:
            k, v = [x.strip() for x in par.split("=", 1)]
            if k:
                out[k.lower().lstrip("_")] = v
    return out


def factura(order, aj=None):
    """¿El cliente pidió factura? Busca en los campos extra del checkout (meta_data), la empresa y la nota.
    Devuelve None o {"seguro": bool, "datos": [(etiqueta, valor)], "resumen": str}."""
    seguro, datos = False, []
    vistos = set()
    propios = campos_factura(aj)
    llenos = 0
    for m in order.get("meta_data") or []:   # campos de factura configurados (Checkout Manager de la web)
        k = str(m.get("key") or "").lower().lstrip("_")
        if k in propios:
            texto = _texto_meta(m.get("value")).strip()
            if texto:
                llenos += 1
                if propios[k] not in vistos:
                    datos.append((propios[k], texto))
                    vistos.add(propios[k])
    if llenos >= 2:
        seguro = True
    for m in order.get("meta_data") or []:
        k = _sin_tildes(str(m.get("key") or "").lower())
        if k.startswith(INTERNOS):
            continue
        texto = _texto_meta(m.get("value")).strip()
        vt = _sin_tildes(texto.lower())
        if not vt or len(vt) > 300:
            continue
        # «Factura» elegido en cualquier campo (tipo de documento, select, radio…) o casilla «factura» marcada
        if vt.startswith("factura") or re.search(r"\bfactura( electronica)?\b", vt) and not re.search(r"\bboleta\b", vt) \
                or ("factura" in k and vt in SI):
            seguro = True
        for clave, etiqueta in (("rut", "RUT"), ("razon", "Razón social"), ("giro", "Giro"), ("empresa", "Empresa"),
                                ("direccion_fact", "Dirección facturación"), ("correo_fact", "Correo facturación")):
            if clave in k and etiqueta not in vistos and vt not in SI:
                datos.append((etiqueta, texto))
                vistos.add(etiqueta)
                if clave in ("razon", "giro"):
                    seguro = True
        if "RUT" not in vistos and RUT_RE.search(texto):
            datos.append(("RUT", RUT_RE.search(texto).group(0)))
            vistos.add("RUT")
    bi = order.get("billing") or {}
    for campo, v in bi.items():
        vt = _sin_tildes(str(v or "").lower())
        if campo not in ("first_name", "last_name", "email") and vt.startswith("factura"):
            seguro = True
    if bi.get("company") and "Razón social" not in vistos and "Empresa" not in vistos:
        datos.append(("Empresa", bi["company"]))
    nota = _sin_tildes((order.get("customer_note") or "").lower())
    if re.search(r"\bfactura", nota):
        seguro = True
    if not seguro and not llenos and not any(e in ("Razón social", "Giro") for e, _ in datos) \
            and not (bi.get("company") and "rut" in nota):
        return None
    return {"seguro": seguro, "datos": datos,
            "resumen": "Pide factura" + (": " + " · ".join(f"{e} {v}" for e, v in datos) if datos else "")}


def preparar(order, aj, por_id, por_sku):
    """Arma todo lo que se mostrará y escribirá en el Drive."""
    lineas = [linea(i, por_id, por_sku) for i in order.get("line_items", [])]
    sh = order.get("shipping") or {}
    bi = order.get("billing") or {}
    nombre = (f"{sh.get('first_name') or bi.get('first_name', '')} {sh.get('last_name') or bi.get('last_name', '')}").strip().lower()
    direccion = ", ".join(x for x in [sh.get("address_1"), sh.get("address_2")] if x)
    pago = tipo_pago(order, aj)
    doc = aj["doc_flow"] if pago == "flow" else aj["doc_transferencia"] if pago == "transferencia" else ""
    return {
        "woo_id": order["id"],
        "numero": order.get("number"),
        "fecha": (order.get("date_created") or "")[:16].replace("T", " "),
        "estado_woo": order.get("status"),
        "total": float(order.get("total") or 0),
        "pago": pago,
        "pago_titulo": order.get("payment_method_title", ""),
        "nota_cliente": order.get("customer_note", ""),
        "factura": factura(order, aj),
        "extra": [(campos_factura(aj).get(k.lower(), k), v) for k, v in datos_extra(order)],
        "sin_equivalencia": [t for t, ok in lineas if not ok],
        "fila": {
            "Documento": "",
            "Comentario": "",
            "Cliente": aj["prefijo_cliente"] + nombre,
            "Pedido": unir([t for t, _ in lineas]),
            "Telefono": (bi.get("phone") or sh.get("phone") or "").replace(" ", ""),
            "Lugar": aj["lugar"],
            "Direccion": direccion,
            "Comuna": (sh.get("city") or "").lower(),
            "Encargado": aj["encargado"],
            "Doc": doc,
            "Empresa": empresa_sugerida(order, aj),
            "Mail": bi.get("email", ""),
        },
    }


COLUMNAS = ["Documento", "Comentario", "Cliente", "Pedido", "Telefono", "Lugar",
            "Direccion", "Comuna", "Encargado", "Doc", "Empresa", "Mail"]
ENCABEZADOS = {"Lugar": "Lugar de preparación", "Direccion": "Dirección", "Doc": "Documento", "Telefono": "Teléfono"}
