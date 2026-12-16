"""Pruebas de la Estación 4. Correr desde la carpeta estacion4:  python -m unittest -v"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import normalizar  # noqa: E402
from clasificador import ColaFIFO, GestorBache, decidir, PaqueteFruta  # noqa: E402
from estacion4 import (  # noqa: E402
    fruta_en_sensor1, orden_sensor1, orden_sensor2, puede_reportar_manual,
    registrar_accion_manual,
)
from fuentes import FuenteArchivos, FuenteE5, ReporteE4  # noqa: E402


def paquete(estado, tamano, conf=0.9):
    return PaqueteFruta(1, 0.0, "L", "G-1", "F1", True, estado, conf, tamano)


class TestNormalizar(unittest.TestCase):
    def test_vocabularios_de_e2(self):
        self.assertEqual(normalizar.estado("buen_estado"), "Buena")              # código real de E2
        self.assertEqual(normalizar.estado("marginalmente_buena"), "Pasable")
        self.assertEqual(normalizar.estado("mal_estado"), "Mala")
        self.assertEqual(normalizar.estado("alta"), "Buena")                     # contrato de E5
        self.assertEqual(normalizar.estado("media"), "Pasable")
        self.assertEqual(normalizar.estado("defectos_visibles"), "Mala")
        self.assertEqual(normalizar.estado("revision"), "Revision")
        self.assertIsNone(normalizar.estado("otra_cosa"))

    def test_vocabularios_de_e3(self):
        self.assertEqual(normalizar.tamano("chico"), "Chica")                     # código real de E3
        self.assertEqual(normalizar.tamano("pequeno"), "Chica")                   # contrato de E5
        self.assertEqual(normalizar.tamano("mediano"), "Mediana")
        self.assertEqual(normalizar.tamano(None, 58.4), "Chica")                  # solo diámetro
        self.assertEqual(normalizar.tamano(None, 58.5), "Mediana")
        self.assertEqual(normalizar.tamano(None, 65.0), "Grande")

    def test_confianza_en_porcentaje(self):
        self.assertAlmostEqual(normalizar.confianza(87.42), 0.8742)
        self.assertAlmostEqual(normalizar.confianza(0.92), 0.92)


class TestRegla(unittest.TestCase):
    def test_cajas(self):
        self.assertEqual(decidir(paquete("Pasable", "Grande")).caja, 1)
        self.assertEqual(decidir(paquete("Pasable", None)).caja, 1)     # pasable no necesita tamaño
        self.assertEqual(decidir(paquete("Buena", "Chica")).caja, 2)
        self.assertEqual(decidir(paquete("Buena", "Mediana")).caja, 2)
        self.assertEqual(decidir(paquete("Buena", "Grande")).caja, 3)

    def test_categorias_para_e5(self):
        self.assertEqual(decidir(paquete("Buena", "Grande")).categoria_final, "exportacion")
        self.assertEqual(decidir(paquete("Buena", "Chica")).categoria_final, "mercado_nacional")
        self.assertEqual(decidir(paquete("Buena", "Mediana")).categoria_final, "exportacion")
        rechazo = decidir(paquete("Mala", "Grande"))
        self.assertEqual((rechazo.categoria_final, rechazo.caja), ("rechazo", 1))
        d = decidir(paquete("Buena", None))
        self.assertEqual((d.categoria_final, d.caja, d.motivo, d.requiere_revision_manual),
                         ("revision_manual", 1, "incompleto", True))
        baja_confianza = decidir(paquete("Buena", "Grande", conf=0.5))
        self.assertEqual((baja_confianza.caja, baja_confianza.categoria_final), (3, "exportacion"))
        self.assertFalse(baja_confianza.requiere_revision_manual)
        self.assertFalse(decidir(paquete("Pasable", None, conf=0.2)).requiere_revision_manual)
        self.assertFalse(decidir(paquete("Mala", None, conf=0.1)).requiere_revision_manual)
        self.assertTrue(decidir(paquete("Revision", "Grande", conf=0.99)).requiere_revision_manual)

    def test_ruta_por_tamano_y_calidad(self):
        chica = decidir(paquete("Buena", "Chica"))
        mediana = decidir(paquete("Buena", "Mediana"))
        grande = decidir(paquete("Buena", "Grande"))
        pasables = (decidir(paquete("Pasable", None)), decidir(paquete("Pasable", "Grande")))
        malas = (decidir(paquete("Mala", None)), decidir(paquete("Mala", "Grande")))
        incompletas = (decidir(paquete("Buena", None)), decidir(paquete("Revision", "Grande")))

        self.assertEqual(orden_sensor1(chica), "D1G")
        for fruta in (mediana, grande):
            with self.subTest(estado=fruta.paquete.estado, tamano=fruta.paquete.tamano):
                self.assertEqual(orden_sensor1(fruta), "P1S")
        self.assertEqual(malas[0].categoria_final, "rechazo")
        for fruta in pasables + malas + incompletas:
            with self.subTest(estado=fruta.paquete.estado, tamano=fruta.paquete.tamano):
                self.assertEqual(orden_sensor1(fruta), "P1-")
        self.assertEqual(orden_sensor2(mediana), "D2Y")
        self.assertEqual(orden_sensor2(grande), "D2Y")
        for fruta in pasables + malas + incompletas:
            self.assertEqual(orden_sensor2(fruta), "P2R")

    def test_eleccion_manual_en_e1_no_descarta_datos_ni_fruta(self):
        cola = ColaFIFO()
        primera = PaqueteFruta(1, 0.0, "L", None, "F1")
        segunda = PaqueteFruta(2, 0.0, "L", None, "F2")
        cola.cola.extend((primera, segunda))

        orden, destino = registrar_accion_manual(primera, "1")

        self.assertEqual((orden, destino), ("D2Y", "servo 1 (selección manual)"))
        self.assertEqual(primera.accion_manual, 1)
        self.assertIs(cola.cola[0], primera)
        self.assertFalse(puede_reportar_manual(primera, primera.t_creacion_monotonic + 1))

    def test_opcion_tres_deja_pasable_pasar_y_reporta_clasificacion_de_e2(self):
        fruta = PaqueteFruta(1, 0.0, "L", None, "F1", True, "Pasable", 0.9)

        orden, destino = registrar_accion_manual(fruta, "3")

        self.assertIsNone(orden)
        self.assertEqual(destino, "pasa sin desvío (selección manual)")
        self.assertEqual(decidir(fruta).categoria_final, "proceso")
        self.assertTrue(puede_reportar_manual(fruta))

    def test_buena_sin_tamano_espera_hasta_diez_segundos_desde_e2(self):
        fruta = PaqueteFruta(1, 0.0, "L", None, "F1", True, "Buena", 0.9)
        fruta.accion_manual = 2
        fruta.t_e2_buena_monotonic = 100.0

        self.assertFalse(puede_reportar_manual(fruta, 109.9))
        self.assertTrue(puede_reportar_manual(fruta, 110.0))

    def test_buena_se_reporta_antes_si_llega_tamano_tardio(self):
        fruta = PaqueteFruta(1, 0.0, "L", None, "F1", True, "Buena", 0.9)
        fruta.accion_manual = 1
        fruta.datos_e3_crudos["tamano"] = "grande"
        fruta.t_e2_buena_monotonic = 100.0

        self.assertTrue(puede_reportar_manual(fruta, 101.0))


class TestCola(unittest.TestCase):
    def test_relleno_por_id_y_fruta_perdida(self):
        c = ColaFIFO(max_transito_s=20)
        c.nueva_fruta(0, "L", "G-1", "F1")
        c.nueva_fruta(25, "L", "G-1", "F2")
        c.rellenar_por_id("G-1", "F2", estado="Buena", tamano="Grande", confianza=0.9)
        d = c.disparo_sensor(30)               # F1 lleva 30 s: se perdió
        self.assertEqual(d.paquete.id_fruta, "F2")
        self.assertEqual([p.id_fruta for p in c.perdidos], ["F1"])

    def test_e2_salta_fotos_invalidas(self):
        c = ColaFIFO()
        c.nueva_fruta(None, foto_valida=False)
        c.nueva_fruta(None, foto_valida=True)
        p = c.rellenar_siguiente("estado", "Buena")
        self.assertEqual(p.n, 2)

    def test_lote_nuevo_cierra_el_anterior(self):
        g = GestorBache()
        c = ColaFIFO()
        for lote in ("L1", "L1", "L2"):
            c.nueva_fruta(0, lote)
            c.rellenar_siguiente("estado", "Pasable")
            g.registrar(c.disparo_sensor(0), 0)
        self.assertEqual(len(g.historial), 1)
        self.assertEqual(g.historial[0]["id_lote"], "L1")
        self.assertEqual(g.historial[0]["total_frutas"], 2)

    def test_cuenta_tamanos_agrupados_en_la_caja_fisica_dos(self):
        gestor = GestorBache()
        for i, tamano in enumerate(("Chica", "Mediana"), start=1):
            fruta = PaqueteFruta(i, 0.0, "L", None, f"M-{i}", True, "Buena", 0.9, tamano)
            gestor.registrar(decidir(fruta), 0.0)
        self.assertEqual(gestor.conteo_actual(), [0, 1, 1, 0])


class TestFuenteArchivos(unittest.TestCase):
    """Usa el formato real de los manifiestos de E1 y del resultado de E2."""

    def test_e1_e2_e3_por_archivos(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "salidas" / "LOTE-X").mkdir(parents=True)
            fuente = FuenteArchivos([str(tmp / "salidas")], str(tmp / "e2.json"), str(tmp / "e3.json"))
            cola = ColaFIFO()

            for i, estado in ((1, "aceptada"), (2, "repetir_captura")):
                (tmp / "salidas" / "LOTE-X" / f"captura_{i}.json").write_text(json.dumps({
                    "version_interfaz": 2, "estacion_origen": 1, "id_lote": "LOTE-X",
                    "id_fruta": f"fruta_00{i}", "timestamp": f"2026-11-18T10:00:0{i}Z",
                    "estado_captura": estado}), encoding="utf-8")
            (tmp / "e2.json").write_text(json.dumps({
                "station_id": 2, "timestamp": 1731950000.123, "predicted_class": "buen_estado",
                "confidence_percent": 91.0}), encoding="utf-8")
            (tmp / "e3.json").write_text(json.dumps({
                "timestamp": 1731950001.0, "tamano": "grande", "diametro_mm": 67.2}), encoding="utf-8")
            fuente.leer(cola)

            self.assertEqual(len(cola), 2)
            p1, p2 = cola.cola
            self.assertEqual((p1.id_lote, p1.id_grupo, p1.estado, p1.tamano), ("LOTE-X", "fruta_001", "Buena", "Grande"))
            self.assertAlmostEqual(p1.confianza, 0.91)
            self.assertFalse(p2.foto_valida)
            self.assertEqual(decidir(p1).caja, 3)

    def test_reporte_e4_cumple_contrato(self):
        reporte = ReporteE4(None)
        c = ColaFIFO()
        c.nueva_fruta(time.time(), "L", id_fruta="M-0001")
        c.rellenar_siguiente("estado", "Buena")
        c.rellenar_siguiente("tamano", "Mediana")
        msg = json.loads(reporte.agregar(c.disparo_sensor())[0].split("E4 -> ", 1)[1])
        self.assertEqual(set(msg), {"id_lote", "id_fruta", "estacion", "timestamp", "datos"})
        self.assertEqual(msg["estacion"], "E4")
        self.assertTrue(msg["timestamp"].endswith("Z"))
        self.assertEqual(msg["id_fruta"], "M-0001")
        self.assertEqual(set(msg["datos"]),
                         {"categoria_final", "probabilidad", "requiere_revision_manual"})


class TestFuenteE5(unittest.TestCase):
    class ClienteFalso:
        def __init__(self):
            self.frutas = [{
                "id_fruta": "M-0002", "ingreso": "2026-12-03T10:00:01Z",
                "calidad_visual": None, "confianza_visual": None,
                "diametro_mm": None, "tamano": None, "categoria_final": None,
            }, {
                "id_fruta": "M-0001", "ingreso": "2026-12-03T10:00:00Z",
                "calidad_visual": None, "confianza_visual": None,
                "diametro_mm": None, "tamano": None, "categoria_final": None,
            }]

        def get(self, ruta, timeout=None):
            if ruta == "/api/v1/estaciones/estado":
                return {"id_lote": "LOTE-X"}
            self.ultima_ruta = ruta
            return {"frutas": self.frutas}

    def test_fuente_lee_v3_y_actualiza_la_fruta_por_id(self):
        cliente = self.ClienteFalso()
        fuente = FuenteE5(cliente)
        cola = ColaFIFO()
        fuente.leer(cola)
        self.assertEqual(len(cola), 2)
        self.assertEqual([p.id_fruta for p in cola], ["M-0001", "M-0002"])
        self.assertEqual(cola.cola[0].id_lote, "LOTE-X")
        self.assertIn("/api/v1/lotes/LOTE-X/frutas?limit=100", cliente.ultima_ruta)

        cliente.frutas[1].update(
            calidad_visual="alta", confianza_visual=0.9, tamano="mediano", diametro_mm=64
        )
        fuente.refrescar(cola)
        self.assertEqual((cola.cola[0].estado, cola.cola[0].tamano), ("Buena", "Mediana"))
        self.assertEqual(cola.cola[0].datos_e2_crudos, {
            "calidad_visual": "alta", "confianza_visual": 0.9,
        })
        self.assertEqual(cola.cola[0].datos_e3_crudos, {
            "tamano": "mediano", "diametro_mm": 64,
        })

    def test_refresca_tamano_e3_antes_de_decidir_en_sensor1(self):
        cliente = self.ClienteFalso()
        fuente = FuenteE5(cliente)
        cola = ColaFIFO()
        fuente.leer(cola)
        cliente.frutas[1].update(
            calidad_visual="alta", confianza_visual=0.46,
            tamano="pequeno", diametro_mm=58.0,
        )

        fruta = fruta_en_sensor1(fuente, cola, time.time())

        self.assertEqual((fruta.paquete.estado, fruta.paquete.tamano, fruta.paquete.diametro_mm),
                         ("Buena", "Chica", 58.0))
        self.assertEqual(orden_sensor1(fruta), "D1G")

    def test_espera_un_reintento_por_tamano_tardio_de_e3(self):
        class ClienteConTamanoTardio(self.ClienteFalso):
            def __init__(self):
                super().__init__()
                self.consultas_frutas = 0
                self.timeouts = []

            def get(self, ruta, timeout=None):
                if "/frutas?" in ruta:
                    self.consultas_frutas += 1
                    self.timeouts.append(timeout)
                    if self.consultas_frutas >= 3:
                        self.frutas[1].update(
                            calidad_visual="alta", confianza_visual=0.49,
                            tamano="grande", diametro_mm=69.8,
                        )
                return super().get(ruta, timeout)

        cliente = ClienteConTamanoTardio()
        fuente = FuenteE5(cliente)
        cola = ColaFIFO()
        fuente.leer(cola)

        fruta = fruta_en_sensor1(fuente, cola, time.time())

        self.assertEqual((fruta.paquete.estado, fruta.paquete.tamano), ("Buena", "Grande"))
        self.assertEqual(orden_sensor1(fruta), "P1S")
        self.assertTrue(all(timeout <= 0.5 for timeout in cliente.timeouts if timeout is not None))

    def test_no_inventa_tamano_si_e3_no_lo_entrega_en_el_margen(self):
        cliente = self.ClienteFalso()
        cliente.frutas[1].update(calidad_visual="alta", confianza_visual=0.49)
        fuente = FuenteE5(cliente)
        cola = ColaFIFO()
        fuente.leer(cola)

        inicio = time.monotonic()
        fruta = fruta_en_sensor1(fuente, cola, time.time())
        transcurrido = time.monotonic() - inicio

        self.assertLess(transcurrido, 0.75)
        self.assertEqual((fruta.categoria_final, fruta.motivo, fruta.paquete.tamano),
                         ("revision_manual", "incompleto", None))


class TestReintentosE5(unittest.TestCase):
    def test_reintenta_el_mismo_payload_v3(self):
        class ClienteFalso:
            ultimo_error = "sin conexión"

            def __init__(self):
                self.payloads = []
                self.estados = [None, 201]

            def post(self, ruta, payload):
                self.payloads.append((ruta, payload.copy()))
                return self.estados.pop(0)

        cliente = ClienteFalso()
        reporte = ReporteE4(cliente)
        d = decidir(paquete("Buena", "Grande"))
        reporte.agregar(d)
        reporte.revisar(time.time() + 10)
        self.assertEqual(len(cliente.payloads), 2)
        self.assertEqual(cliente.payloads[0], cliente.payloads[1])


class TestArduinoSimulado(unittest.TestCase):
    def test_solo_habilita_sensor2_con_orden_p1s(self):
        from arduino import ArduinoSimulado

        cola = ColaFIFO()
        cola.nueva_fruta(time.time() - 1, "L", id_fruta="M-0001")
        simulado = ArduinoSimulado(cola, retardo_s=0)
        self.assertEqual(simulado.eventos(), ["S1"])
        simulado.accion("P1-")
        self.assertEqual(simulado.eventos(), [])
        simulado.accion("P1S")
        self.assertEqual(simulado.eventos(), ["S2"])
        self.assertEqual(simulado.eventos(), [])


if __name__ == "__main__":
    unittest.main()
