"""
Programa principal de la Estación 4: recibe E1/E2/E3, decide la caja, mueve el servo,
lleva las métricas del lote, informa a E5 y muestra la predicción de la IA.

Ejemplos:
  # Línea real: datos desde la API de E5 y Arduino en COM3
  python estacion4.py --fuente e5 --e5 http://192.168.0.10:8000 --puerto COM3

  # Datos desde los archivos que generan hoy E1 y E2 (sin red)
  python estacion4.py --fuente archivos --e1 ../estacion1/salidas_estacion2 \
      --e2 /dev/shm/estacion2_result.json --e3 /dev/shm/estacion3_result.json --puerto /dev/ttyACM0

  # Probar el modo manual sin Arduino; las órdenes se simulan
  python estacion4.py --fuente e5 --e5 http://localhost:8000 --simular-arduino
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import time
from collections import deque
from datetime import datetime
from threading import Thread

import config
from clasificador import ColaFIFO, Decision, GestorBache, PaqueteFruta, decidir
from fuentes import ClienteE5, FuenteArchivos, FuenteE5, ReporteE4


def log(msg: str):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def orden_sensor1(d: Decision) -> str:
    if d.motivo != "ok" or d.paquete.estado in ("Pasable", "Mala"):
        return "P1-"
    if d.paquete.estado == "Buena" and d.paquete.tamano == "Chica":
        return "D1G"
    if d.paquete.estado == "Buena" and d.paquete.tamano in ("Mediana", "Grande"):
        return "P1S"
    return "P1-"


def orden_sensor2(d: Decision) -> str:
    if d.motivo != "ok" or d.paquete.estado in ("Pasable", "Mala"):
        return "P2R"
    if d.paquete.estado == "Buena" and d.paquete.tamano in ("Mediana", "Grande"):
        return "D2Y"
    return "P2R"


def registrar_accion_manual(paquete: PaqueteFruta, opcion: str) -> tuple[str | None, str]:
    """Guarda la ruta física elegida sin retirar ni clasificar la fruta."""
    if opcion not in ("1", "2", "3"):
        raise ValueError("La opción manual debe ser 1, 2 o 3")
    if paquete.accion_manual is not None:
        raise ValueError("La ruta física de esta fruta ya fue seleccionada")

    paquete.accion_manual = int(opcion)
    if opcion == "1":
        return "D2Y", "servo 1 (selección manual)"
    if opcion == "2":
        return "D1G", "servo 2 (selección manual)"
    return None, "pasa sin desvío (selección manual)"


def datos_crudos(paquete: PaqueteFruta) -> str:
    valores = {
        "id_lote": paquete.id_lote,
        "id_fruta": paquete.id_fruta,
        "E2": {
            clave: paquete.datos_e2_crudos.get(clave)
            for clave in ("calidad_visual", "confianza_visual")
        },
        "E3": {
            clave: paquete.datos_e3_crudos.get(clave)
            for clave in ("tamano", "diametro_mm")
        },
    }
    return json.dumps(valores, ensure_ascii=False, sort_keys=True)


def e2_recibido(paquete: PaqueteFruta) -> bool:
    return paquete.estado is not None or any(
        valor is not None for valor in paquete.datos_e2_crudos.values()
    )


def e3_recibido(paquete: PaqueteFruta) -> bool:
    return paquete.tamano is not None or paquete.diametro_mm is not None or any(
        valor is not None for valor in paquete.datos_e3_crudos.values()
    )


def puede_reportar_manual(paquete: PaqueteFruta, ahora: float | None = None) -> bool:
    if paquete.accion_manual is None:
        return False
    ahora = time.monotonic() if ahora is None else ahora
    if not e2_recibido(paquete):
        return ahora - paquete.t_creacion_monotonic >= config.ESPERA_DATOS_MANUAL_S
    if paquete.estado == "Buena" and paquete.tamano is None:
        if e3_recibido(paquete):
            return True
        inicio_espera = paquete.t_e2_buena_monotonic or paquete.t_creacion_monotonic
        return ahora - inicio_espera >= config.ESPERA_DATOS_MANUAL_S
    return True


def destino_manual(paquete: PaqueteFruta) -> str:
    if paquete.accion_manual is None:
        raise ValueError("La fruta todavía no tiene una ruta manual")
    return {
        1: "servo 1 (selección manual)",
        2: "servo 2 (selección manual)",
        3: "pasa sin desvío (selección manual)",
    }[paquete.accion_manual]


def fruta_en_sensor1(fuente, cola: ColaFIFO, momento: float):
    if not isinstance(fuente, FuenteE5) or not cola.cola:
        return cola.disparo_sensor(momento)

    paquete = cola.cola[0]
    if paquete.estado is not None and not (
        paquete.estado == "Buena" and paquete.tamano is None
    ):
        return cola.disparo_sensor(momento)

    limite = time.monotonic() + config.ESPERA_TAMANO_E3_S
    while paquete.estado is None or (
        paquete.estado == "Buena" and paquete.tamano is None
    ):
        restante = limite - time.monotonic()
        if restante <= 0:
            break
        fuente.refrescar(cola, timeout=restante)
        restante = limite - time.monotonic()
        if restante > 0 and (
            paquete.estado is None or
            (paquete.estado == "Buena" and paquete.tamano is None)
        ):
            time.sleep(min(0.1, restante))
    return cola.disparo_sensor(momento)


class PrediccionLote:
    """Predicción en vivo de cómo terminará el lote (IA). Opcional: si no hay modelo, se omite."""

    def __init__(self, cada_n: int = 10):
        self.cada_n = cada_n
        self.modelo = None
        if os.path.exists(config.RUTA_MODELO):
            from predecir import cargar_modelo
            self.modelo = cargar_modelo()
            log(f"IA cargada desde {config.RUTA_MODELO}")
        else:
            log(f"IA no disponible (falta {config.RUTA_MODELO}; correr entrenar.py)")

    def tal_vez_predecir(self, gestor: GestorBache):
        if self.modelo is None or not gestor.activo:
            return
        vistas = gestor.conteo_actual()
        if sum(vistas) == 0 or sum(vistas) % self.cada_n:
            return
        from predecir import historial_para_prediccion, predecir_proximo
        hist = historial_para_prediccion()
        if hist is None:
            return
        ahora = datetime.now()
        r = predecir_proximo(self.modelo, hist, gestor.tiempo_muerto_actual(),
                             ahora.hour + ahora.minute / 60, vistas)
        probs = "  ".join(f"{k} {v:.0%}" for k, v in r["probabilidades"].items())
        log(f"IA lote {gestor.id_lote} ({sum(vistas)} frutas): {r['categoria']}  [{probs}]")


def main():
    ap = argparse.ArgumentParser(description="Estación 4: decisión y servo")
    ap.add_argument("--fuente", choices=["e5", "archivos"], default="e5")
    ap.add_argument("--modo", choices=["manual", "sensores"], default="manual",
                    help="manual (predeterminado) o sensores físicos")
    ap.add_argument("--e5", default=config.URL_E5, help="URL de la API de E5")
    ap.add_argument("--sin-envio", action="store_true", help="no enviar las decisiones a E5")
    ap.add_argument("--e1", nargs="*", default=[], help="carpeta(s) donde E1 deja sus manifiestos JSON")
    ap.add_argument("--e2", default=None, help="archivo de resultado de E2 (estacion2_result.json)")
    ap.add_argument("--e3", default=None, help="archivo de resultado de E3")
    ap.add_argument("--puerto", default=config.PUERTO_ARDUINO)
    ap.add_argument("--simular-arduino", action="store_true")
    ap.add_argument("--retardo-sim", type=float, default=3.0, help="segundos hasta el servo (simulado)")
    ap.add_argument("--duracion", type=float, default=0, help="segundos a correr (0 = sin fin)")
    a = ap.parse_args()

    cola = ColaFIFO()
    gestor = GestorBache(config.RUTA_HISTORIAL)
    cliente = ClienteE5(a.e5)
    if a.fuente == "e5":
        fuente = FuenteE5(cliente)
        log(f"Leyendo E1/E2/E3 desde E5 en {a.e5}")
    else:
        fuente = FuenteArchivos(a.e1, a.e2, a.e3)
        log(f"Leyendo archivos: E1={a.e1} E2={a.e2} E3={a.e3}")
    log(f"Modo de decisión: {a.modo}")
    reporte = ReporteE4(None if a.sin_envio else cliente)

    if a.simular_arduino:
        from arduino import ArduinoSimulado
        arduino = ArduinoSimulado(cola, a.retardo_sim)
        log("Arduino SIMULADO")
    else:
        from arduino import Arduino
        arduino = Arduino(a.puerto, config.BAUDIOS)
        log(f"Arduino en {a.puerto}")
    ia = PrediccionLote()
    pendientes_sensor2 = deque()
    error_mostrado = None
    respuestas_manuales = queue.Queue()
    fruta_en_prompt = None
    ultimo_dato_prompt = None

    def pedir_opcion_manual(paquete: PaqueteFruta):
        Thread(
            target=lambda: respuestas_manuales.put(
                input(
                    f"{paquete.id_fruta}: activar servo 1, servo 2 o pasar? [1/2/3]: "
                ).strip()
            ),
            daemon=True,
        ).start()

    def mostrar_error_e5():
        nonlocal error_mostrado
        if cliente.ultimo_error == error_mostrado:
            return
        error_mostrado = cliente.ultimo_error
        if error_mostrado:
            log(error_mostrado)
            arduino.accion("ERR")

    def contabilizar_decision(d, momento: float):
        gestor.registrar(d, momento)
        ia.tal_vez_predecir(gestor)

    def reportar_salida(d, destino: str):
        p = d.paquete
        log(f"{p.id_fruta}: {p.estado} {p.tamano} -> {destino} "
            f"= {d.categoria_final} [{d.motivo}]")
        for msg in reporte.agregar(d):
            log(msg)
        if not a.sin_envio:
            mostrar_error_e5()

    ultima_consulta = 0.0
    inicio = time.time()
    try:
        while not a.duracion or time.time() - inicio < a.duracion:
            t = time.time()
            if t - ultima_consulta >= config.CONSULTA_E5_CADA_S:
                ultima_consulta = t
                for ev in fuente.leer(cola):
                    log(ev)
                if a.fuente == "e5":
                    mostrar_error_e5()

            if a.modo == "manual":
                if fruta_en_prompt is not None:
                    nuevos_datos = datos_crudos(fruta_en_prompt)
                    if nuevos_datos != ultimo_dato_prompt:
                        log(f"Datos crudos recibidos: {nuevos_datos}")
                        ultimo_dato_prompt = nuevos_datos
                    try:
                        opcion = respuestas_manuales.get_nowait()
                    except queue.Empty:
                        pass
                    else:
                        if opcion not in ("1", "2", "3"):
                            log("Opción no válida; use 1, 2 o 3.")
                            pedir_opcion_manual(fruta_en_prompt)
                        else:
                            paquete = fruta_en_prompt
                            orden, destino = registrar_accion_manual(paquete, opcion)
                            if orden:
                                arduino.accion(orden)
                            log(f"{paquete.id_fruta}: acción física {destino}")
                            fruta_en_prompt = None
                            ultimo_dato_prompt = None

                if fruta_en_prompt is None:
                    fruta_en_prompt = next(
                        (p for p in cola if p.accion_manual is None), None
                    )
                    if fruta_en_prompt is not None:
                        ultimo_dato_prompt = datos_crudos(fruta_en_prompt)
                        log(
                            f"{fruta_en_prompt.id_fruta}: fruta detectada en E1; "
                            f"datos crudos {ultimo_dato_prompt}"
                        )
                        pedir_opcion_manual(fruta_en_prompt)

                while cola.cola:
                    paquete = cola.cola[0]
                    if not puede_reportar_manual(paquete):
                        break
                    d = decidir(paquete)
                    contabilizar_decision(d, time.time())
                    reportar_salida(d, destino_manual(paquete))
                    cola.cola.popleft()

            for ev in arduino.eventos():
                if a.modo == "manual" and ev in ("S1", "S2"):
                    continue
                if ev == "S1":
                    t = time.time()
                    perdidos = len(cola.perdidos)
                    d = fruta_en_sensor1(fuente, cola, t)
                    for p in cola.perdidos[perdidos:]:
                        log(f"fruta perdida: {p.id_fruta or p.id_grupo} (nunca llegó al servo)")
                    if d is None:
                        arduino.accion("ERR")
                        log("sensor 1 sin fruta en la cola; revisar sincronización de E1-E4")
                        continue
                    if d.paquete.estado == "Buena" and d.paquete.tamano is None:
                        log(f"{d.paquete.id_fruta}: E3 no entregó tamaño en "
                            f"{config.ESPERA_TAMANO_E3_S:.1f} s; requiere revisión manual")
                    contabilizar_decision(d, t)
                    orden = orden_sensor1(d)
                    arduino.accion(orden)
                    if orden == "P1S":
                        pendientes_sensor2.append(d)
                        log(f"{d.paquete.id_fruta}: pasa el primer sensor; continúa al sensor 2")
                    elif orden == "P1-":
                        reportar_salida(d, "pasa sin desvío")
                    else:
                        reportar_salida(d, "servo 2")
                elif ev == "S2":
                    if not pendientes_sensor2:
                        arduino.accion("ERR")
                        log("sensor 2 sin fruta pendiente; revisar sincronización o desvío 1")
                        continue
                    d = pendientes_sensor2.popleft()
                    orden = orden_sensor2(d)
                    arduino.accion(orden)
                    if pendientes_sensor2:
                        arduino.accion("P1S")
                    destino = "servo 1" if orden == "D2Y" else "pasa sin desvío"
                    if orden == "P2E":
                        destino = "pasa con alerta"
                    reportar_salida(d, destino)
                else:
                    log(f"Arduino: {ev}")

            if a.modo != "manual" or not cola.cola:
                fila = gestor.revisar_inactividad(t)
                if fila:
                    log(f"lote cerrado por inactividad: {fila}")
            for msg in reporte.revisar(t):
                log(msg)
            if not a.sin_envio:
                mostrar_error_e5()
            time.sleep(0.01)
    except KeyboardInterrupt:
        pass
    finally:
        fila = gestor.cerrar()
        if fila:
            log(f"lote cerrado al salir: {fila}")
        if a.modo == "manual" and cola.cola:
            log(f"quedan {len(cola)} fruta(s) sin reporte E4 al cerrar")
        for msg in reporte.revisar(float("inf")):
            log(msg)
        arduino.cerrar()


if __name__ == "__main__":
    main()
