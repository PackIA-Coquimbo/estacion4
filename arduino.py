"""Comunicacion serial con los dos desviadores de la Estacion 4."""
from __future__ import annotations

import time


_ORDENES = {"D1G", "D1E", "D2Y", "D2E", "P1-", "P1S", "P2R", "P2E", "ERR"}


class Arduino:
    def __init__(self, puerto: str, baudios: int = 9600):
        import serial  # pip install pyserial
        self.s = serial.Serial(puerto, baudios, timeout=0)
        time.sleep(2.0)            # el Arduino se reinicia al abrir el puerto
        self._buffer = ""

    def eventos(self) -> list[str]:
        self._buffer += self.s.read(self.s.in_waiting or 1).decode("ascii", "ignore")
        *lineas, self._buffer = self._buffer.split("\n")
        return [l.strip() for l in lineas if l.strip()]

    def accion(self, orden: str):
        if orden not in _ORDENES:
            raise ValueError(f"Orden serial no admitida: {orden}")
        self.s.write(f"{orden}\n".encode("ascii"))

    def cerrar(self):
        self.s.close()


class ArduinoSimulado:
    """Simula el paso secuencial por los dos sensores y registra las acciones."""

    def __init__(self, cola, retardo_s: float = 3.0):
        self.cola = cola
        self.retardo_s = retardo_s
        self.movimientos: list[str] = []
        self._avisados: set[int] = set()
        self._sensor2_pendiente = False
        self._momento_sensor2 = 0.0

    def eventos(self) -> list[str]:
        ahora = time.time()
        if self._sensor2_pendiente:
            if ahora >= self._momento_sensor2:
                self._sensor2_pendiente = False
                return ["S2"]
            return []
        if self.cola.cola:
            paquete = self.cola.cola[0]
            if paquete.n not in self._avisados and ahora - paquete.t_entrada >= self.retardo_s:
                self._avisados.add(paquete.n)
                return ["S1"]
        return []

    def accion(self, orden: str):
        if orden not in _ORDENES:
            raise ValueError(f"Orden serial no admitida: {orden}")
        self.movimientos.append(orden)
        if orden == "P1S":
            self._sensor2_pendiente = True
            self._momento_sensor2 = time.time() + self.retardo_s

    def cerrar(self):
        pass
