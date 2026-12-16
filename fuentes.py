"""Fuentes de datos E1/E2/E3 y envío de decisiones de E4 a Estación 5."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import config
import normalizar
from clasificador import ColaFIFO, Decision


def ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _orden_natural(s: str):
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", s or "")]


# ---------------------------------------------------------------------------
# HTTP con E5 (solo librería estándar)
# ---------------------------------------------------------------------------
class ClienteE5:
    def __init__(self, url=config.URL_E5, timeout=config.TIMEOUT_HTTP_S):
        self.url = url.rstrip("/")
        self.timeout = timeout
        self.ultimo_error: str | None = None

    def _pedir(self, metodo, ruta, cuerpo=None, timeout=None):
        datos = None if cuerpo is None else json.dumps(cuerpo).encode("utf-8")
        req = urllib.request.Request(self.url + ruta, data=datos, method=metodo)
        req.add_header("Accept", "application/json")
        if datos is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout if timeout is None else timeout) as r:
                texto = r.read().decode("utf-8")
                self.ultimo_error = None
                return r.status, (json.loads(texto) if texto else None)
        except urllib.error.HTTPError as e:
            self.ultimo_error = f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}"
            return e.code, None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            self.ultimo_error = f"sin conexión con E5 ({e})"
            return None, None

    def get(self, ruta, timeout=None):
        status, datos = self._pedir("GET", ruta, timeout=timeout)
        return datos if status == 200 else None

    def post(self, ruta, cuerpo) -> int | None:
        return self._pedir("POST", ruta, cuerpo)[0]


class FuenteE5:
    def __init__(self, cliente: ClienteE5):
        self.cliente = cliente
        self.lote: str | None = None
        self.frutas_vistas: set[tuple[str, str]] = set()

    def leer(self, cola: ColaFIFO) -> list[str]:
        eventos = []
        estado = self.cliente.get("/api/v1/estaciones/estado")
        lote = estado.get("id_lote") if isinstance(estado, dict) else None
        if not lote:
            return eventos
        if lote != self.lote:
            self.lote = lote
            eventos.append(f"lote activo en E5: {lote}")

        lotes_pendientes = {p.id_lote for p in cola if p.id_lote}
        lotes_pendientes.add(lote)
        for id_lote in sorted(lotes_pendientes):
            frutas = self._frutas_lote(id_lote)
            if frutas is None:
                continue
            nuevos = self._actualizar_frutas(cola, id_lote, frutas, agregar_nuevas=(id_lote == lote))
            if nuevos:
                eventos.append(f"E5: {nuevos} fruta(s) nueva(s) en {id_lote}")
        return eventos

    def refrescar(self, cola: ColaFIFO, timeout=None):
        """Actualiza los datos de las frutas en tránsito justo antes de decidir."""
        limite = time.monotonic() + timeout if timeout is not None else None
        for id_lote in sorted({p.id_lote for p in cola if p.id_lote}):
            restante = max(0.001, limite - time.monotonic()) if limite is not None else None
            if limite is not None and restante <= 0.001:
                break
            frutas = self._frutas_lote(id_lote, timeout=restante)
            if frutas is not None:
                self._actualizar_frutas(cola, id_lote, frutas, agregar_nuevas=False)

    def _frutas_lote(self, id_lote: str, timeout=None) -> list[dict] | None:
        ruta = f"/api/v1/lotes/{quote(id_lote, safe='')}/frutas?limit=100"
        respuesta = self.cliente.get(ruta, timeout=timeout) if timeout is not None else self.cliente.get(ruta)
        if not isinstance(respuesta, dict) or not isinstance(respuesta.get("frutas"), list):
            return None
        return respuesta["frutas"]

    def _actualizar_frutas(self, cola: ColaFIFO, id_lote: str, frutas: list[dict],
                           agregar_nuevas: bool) -> int:
        nuevos = 0
        frutas_ordenadas = sorted(
            frutas,
            key=lambda f: (str(f.get("ingreso") or ""), _orden_natural(f.get("id_fruta", ""))),
        )
        for fruta in frutas_ordenadas:
            id_fruta = fruta.get("id_fruta")
            if not id_fruta:
                continue
            clave = (id_lote, id_fruta)
            paquete = next(
                (p for p in cola if p.id_lote == id_lote and p.id_fruta == id_fruta),
                None,
            )
            if paquete is None and clave not in self.frutas_vistas:
                if agregar_nuevas and fruta.get("categoria_final") is None:
                    paquete = cola.nueva_fruta(
                        None, id_lote=id_lote, id_fruta=id_fruta,
                        foto_valida=True,
                    )
                    nuevos += 1
                self.frutas_vistas.add(clave)
            if paquete is not None:
                paquete.datos_e2_crudos.update({
                    clave: fruta[clave]
                    for clave in ("calidad_visual", "confianza_visual")
                    if clave in fruta
                })
                paquete.datos_e3_crudos.update({
                    clave: fruta[clave]
                    for clave in ("tamano", "diametro_mm")
                    if clave in fruta
                })
                estado = normalizar.estado(fruta.get("calidad_visual"))
                confianza = normalizar.confianza(fruta.get("confianza_visual"))
                tamano = normalizar.tamano(fruta.get("tamano"), fruta.get("diametro_mm"))
                if estado is not None:
                    if estado == "Buena" and paquete.t_e2_buena_monotonic is None:
                        paquete.t_e2_buena_monotonic = time.monotonic()
                    paquete.estado = estado
                if confianza is not None:
                    paquete.confianza = confianza
                if tamano is not None:
                    paquete.tamano = tamano
                if fruta.get("diametro_mm") is not None:
                    paquete.diametro_mm = fruta["diametro_mm"]
        return nuevos


# ---------------------------------------------------------------------------
# Archivos (formato actual de E1 y E2)
# ---------------------------------------------------------------------------
def _leer_json(ruta: Path):
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None          # no existe o se está escribiendo: se reintenta en la próxima vuelta


class FuenteArchivos:
    def __init__(self, carpetas_e1: list[str], archivo_e2: str | None, archivo_e3: str | None):
        self.carpetas_e1 = [Path(c) for c in carpetas_e1]
        self.archivo_e2 = Path(archivo_e2) if archivo_e2 else None
        self.archivo_e3 = Path(archivo_e3) if archivo_e3 else None
        self.vistos: set[Path] = set()
        self.ts_e2 = self.ts_e3 = None
        # Lo que ya estaba antes de partir no se procesa
        for c in self.carpetas_e1:
            self.vistos.update(c.rglob("*.json") if c.exists() else [])
        for attr, arch in (("ts_e2", self.archivo_e2), ("ts_e3", self.archivo_e3)):
            datos = _leer_json(arch) if arch else None
            setattr(self, attr, datos.get("timestamp") if datos else None)

    def refrescar(self, cola: ColaFIFO, timeout=None):
        pass                      # los archivos ya se leen en cada vuelta

    def leer(self, cola: ColaFIFO) -> list[str]:
        eventos = []
        nuevos = []
        for c in self.carpetas_e1:
            if c.exists():
                nuevos += [p for p in c.rglob("*.json") if p not in self.vistos]
        manifiestos = []
        for ruta in nuevos:
            m = _leer_json(ruta)
            if m is None:
                continue
            self.vistos.add(ruta)
            if "id_fruta" in m:
                manifiestos.append(m)
        for m in sorted(manifiestos, key=lambda m: m.get("timestamp", "")):
            aceptada = m.get("estado_captura") == "aceptada"
            # En modo archivos, la fruta también es su unidad de identidad.
            cola.nueva_fruta(None, m.get("id_lote"), m["id_fruta"], "F1", aceptada)
            eventos.append(f"E1: fruta {m['id_fruta']} ({m.get('estado_captura')})")

        r2 = _leer_json(self.archivo_e2) if self.archivo_e2 else None
        if r2 and r2.get("timestamp") != self.ts_e2:
            self.ts_e2 = r2.get("timestamp")
            clase = r2.get("predicted_class") or r2.get("calidad_visual")
            conf = r2.get("confidence_percent", r2.get("confianza_visual"))
            if conf is None and clase in (r2.get("probabilities") or {}):
                conf = r2["probabilities"][clase]
            estado = normalizar.estado(clase) or "Revision"
            p = cola.rellenar_siguiente("estado", estado,
                                        confianza=normalizar.confianza(conf),
                                        datos_e2_crudos={
                                            k: r2[k] for k in (
                                                "predicted_class", "calidad_visual",
                                                "confidence_percent", "confianza_visual",
                                            ) if k in r2
                                        },
                                        t_e2_buena_monotonic=(
                                            time.monotonic() if estado == "Buena" else None
                                        ))
            eventos.append(f"E2: {clase} -> fruta #{p.n if p else '¿sin paquete?'}")

        r3 = _leer_json(self.archivo_e3) if self.archivo_e3 else None
        if r3 and r3.get("timestamp") != self.ts_e3:
            self.ts_e3 = r3.get("timestamp")
            tam = normalizar.tamano(r3.get("tamano"), r3.get("diametro_mm"))
            p = cola.rellenar_siguiente(
                "tamano", tam or "Mediana", diametro_mm=r3.get("diametro_mm"),
                datos_e3_crudos={
                    k: r3[k] for k in ("tamano", "diametro_mm") if k in r3
                })
            eventos.append(f"E3: {tam} -> fruta #{p.n if p else '¿sin paquete?'}")
        return eventos


# ---------------------------------------------------------------------------
# Envío de decisiones a E5 (contrato v3: un mensaje por fruta)
# ---------------------------------------------------------------------------
class ReporteE4:
    def __init__(self, cliente: ClienteE5 | None):
        self.cliente = cliente
        self.pendientes: list[tuple[dict, int, float]] = []
        self.enviados = 0

    def agregar(self, d: Decision) -> list[str]:
        p = d.paquete
        if not p.id_lote or not p.id_fruta:
            return [f"no se envió E4 a E5: falta id_lote o id_fruta ({p.id_lote}/{p.id_fruta})"]
        msg = {
            "id_lote": p.id_lote,
            "id_fruta": p.id_fruta,
            "estacion": "E4",
            "timestamp": ahora_iso(),
            "datos": {
                "categoria_final": d.categoria_final,
                "probabilidad": round(min(max(d.probabilidad, 0.0), 1.0), 3),
                "requiere_revision_manual": bool(d.requiere_revision_manual),
            },
        }
        return self._post(msg, 0)

    def revisar(self, t: float | None = None) -> list[str]:
        """Reintenta los mensajes fallidos sin cambiar su timestamp ni su contenido."""
        t = time.time() if t is None else t
        log = []
        pendientes, self.pendientes = self.pendientes, []
        reintentar = []
        for msg, intentos, proximo_intento in pendientes:
            if t >= proximo_intento:
                reintentar.append((msg, intentos))
            else:
                self.pendientes.append((msg, intentos, proximo_intento))
        for msg, intentos in reintentar:
            log += self._post(msg, intentos)
        return log

    def _post(self, msg, intentos) -> list[str]:
        if self.cliente is None:
            return [f"(sin E5) E4 -> {json.dumps(msg, ensure_ascii=False)}"]
        status = self.cliente.post("/api/v1/ingest/e4", msg)
        if status in (200, 201):
            self.enviados += 1
            return [f"E5 recibió E4 de {msg['id_fruta']}"]
        if status == 422:
            return [f"E5 rechazó E4 de {msg['id_fruta']}: {self.cliente.ultimo_error}"]
        if status == 409:
            return [f"conflicto al enviar E4 de {msg['id_fruta']}: {self.cliente.ultimo_error}"]
        proximo_intento = time.time() + min(0.5 * (2 ** intentos), 8.0)
        self.pendientes.append((msg, intentos + 1, proximo_intento))
        return [f"no se pudo enviar E4 de {msg['id_fruta']} "
                f"(intento {intentos + 1}; se reintentará): {self.cliente.ultimo_error}"]