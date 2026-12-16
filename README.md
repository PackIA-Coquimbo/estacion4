# Estación 4 — Decisión, servo e IA de lotes

Recibe las lecturas v3 de E1, E2 y E3 desde E5. La laptop ejecuta Python, aplica la
regla de clasificación y envía a E5 una decisión por mandarina. En el modo predeterminado,
la consola permite elegir manualmente el servo; el Arduino Uno R3 continúa accionando los
servos por USB serial, pero E4 ignora las entradas de los sensores.

```
E1/E2/E3 ──LAN──> E5 <──LAN──> Laptop E4 ──USB serial──> Arduino ──> servos
                                  Python
                                  consola + IA
```

## Flujo físico

E4 consulta E5 y conserva los datos de cada fruta en una cola FIFO. En el modo manual
(predeterminado), al aparecer una fruta de E1 la consola muestra sus datos crudos de E2/E3
y pregunta `Activar servo 1, servo 2 o pasar? [1/2/3]`. Puedes responder inmediatamente o
esperar mientras E4 sigue consultando E5 y muestra los valores de E2/E3 a medida que llegan.
La acción del servo es independiente de la clasificación: E4 mantiene la fruta y sus datos
en la cola para calcular y reportar a E5 la clasificación basada en las estaciones, que
también alimenta las métricas de la IA.

- `1` activa servo 1; `2` activa servo 2; `3` deja pasar sin activar ningún servo.
- La clasificación de E2/E3 no se reemplaza por la selección física. Por ejemplo, si E2
  informa Pasable y eliges `3`, E4 reporta `proceso`; si eliges un servo, reporta igualmente
  la categoría determinada por E2/E3.
- Una Buena necesita tamaño de E3 para su clasificación comercial. E4 espera hasta 10 s
  desde que E2 informa Buena; si E3 no entrega tamaño, reporta `revision_manual`. Si E2 no
  llega dentro de 10 s desde E1, la fruta también se reporta como `revision_manual`.
- Las frutas se preguntan en orden FIFO; después de registrar una opción, se muestra la
  siguiente fruta, aunque E4 conserve la anterior pendiente de sus datos de clasificación.

- En el modo alternativo `--modo sensores`, se conserva el flujo físico anterior:
  buena chica → sensor 1/servo 2; buena mediana o grande → sensor 1, luego sensor 2/servo 1.
- Los datos de origen y las decisiones E4 siguen asociados por `id_lote` y `id_fruta`;
  la selección manual no cambia el payload que se comunica a E5.
- D1 acciona físicamente el servo 2; D2 acciona el servo 1. Cada movimiento espera 500 ms
  después de recibir la orden. La parada remota con E6 todavía no está integrada.
- En el modo `--modo sensores`, E4 asocia S1 y S2 por orden FIFO solo para las buenas
  medianas/grandes. Si el primer desvío falla físicamente, el segundo sensor no se habilita.
- El lote de E4 cambia cuando se procesa la primera fruta del lote nuevo, por sensor o
  mediante una elección en consola.
- **Tiempo muerto:** el tiempo entre la última fruta de una caja y la primera de la
  siguiente. La IA lo usa para detectar cambios de proveedor.

## Archivos

| Archivo | Qué hace |
|---|---|
| `estacion4.py` | Programa principal |
| `config.py` | IP de E5, puerto del Arduino, límites de tamaño, cajas y categorías. **Lo ajustable está aquí.** |
| `normalizar.py` | Traduce los nombres que usa cada estación a uno solo |
| `clasificador.py` | Cola FIFO por fruta, regla del servo y métricas del lote |
| `fuentes.py` | Lee frutas v3 de E5, actualiza E2/E3 por `id_fruta` y envía E4 |
| `arduino.py` | Comunicación serial con el Arduino (y uno simulado para probar) |
| `main/main.ino` | Firmware operativo del Arduino: dos sensores, dos servos y cuatro LEDs |
| `main.cpp` | Archivo legado; no cargarlo como firmware de E4 |
| `simulador.py`, `features.py`, `entrenar.py`, `predecir.py` | La IA que predice el lote |
| `tests/` | Pruebas: `python -m unittest discover -s tests -v` |

## Cómo correrlo

Desde PowerShell, en la carpeta `estacion4`:

```
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Si Windows bloquea la activación del entorno, ejecuta `.\.venv\Scripts\python.exe`
en vez de activar el entorno.

```
python simulador.py        # genera datos/historial_simulado.csv (~3.000 lotes)
python entrenar.py         # genera modelos/modelo_lotes.joblib (~40 s)

# Modo manual (predeterminado): E5 por LAN y Arduino/servos por USB
python estacion4.py --fuente e5 --e5 http://192.168.0.10:8000 --puerto COM3

# Volver al modo de sensores físicos
python estacion4.py --fuente e5 --e5 http://192.168.0.10:8000 --puerto COM3 --modo sensores

# Sin Arduino (prueba; las órdenes se registran en el simulador)
python estacion4.py --fuente e5 --e5 http://192.168.0.10:8000 --simular-arduino
```

`datos/` y `modelos/` no se suben a GitHub: se regeneran con los dos primeros comandos.

## Red y responsabilidades

- Conecta el Arduino a la laptop por USB; el puerto serial se configura con `--puerto`
  (por ejemplo, `COM3` en Windows).
- Conecta la laptop, E5 y las demás estaciones al mismo router por cable Ethernet
  (puertos LAN). E5 debe estar operativo en `http://192.168.0.10:8000`.
- E1 asigna `id_fruta`; E1, E2 y E3 envían sus lecturas a E5. E4 consulta el lote activo
  y las frutas por `GET /api/v1/estaciones/estado` y
  `GET /api/v1/lotes/{id_lote}/frutas?limit=100`, y actualiza cada fruta por su ID.
- E4 lee las frutas desde `GET /api/v1/lotes/{id_lote}/frutas?limit=100`; en modo manual
  la consola elige el servo y la laptop envía la orden serial; en ambos modos registra el resultado en
  `POST /api/v1/ingest/e4`. Los reintentos conservan el mismo payload.
- La IA Python no se carga en el Arduino Uno R3: se ejecuta en la laptop. El Arduino
  recibe órdenes de desvío desde la laptop. El modo manual ignora los mensajes de sensor
  `S1`/`S2`; el modo `--modo sensores` usa el flujo secuencial anterior.

Inicia E4 antes de alimentar la cinta. Al arrancar, E4 incorpora frutas del lote actual
que todavía no tengan decisión E4 registrada; asegúrate de que la cinta esté vacía si se
reinicia la aplicación para evitar reclasificar una fruta que ya pasó físicamente. E5
entrega como máximo las 100 frutas más recientes por consulta; evita iniciar o reiniciar
con más de 100 frutas pendientes de decisión en un mismo lote, ya que E4 no podría
recuperar las más antiguas con la API disponible.

Para verificar conectividad desde Windows, ejecuta `ping 192.168.0.10` y luego
`curl.exe http://192.168.0.10:8000/api/v1/estaciones/estado`.

**Modo `archivos` (pruebas locales, sin integración por red):**
- **E1:** manifiestos JSON por fruta en una carpeta (`--e1 ../estacion1/salidas_estacion2`).
- **E2:** `estacion2_result.json`, que se sobrescribe en cada fruta (`--e2 /dev/shm/estacion2_result.json`).
- **E3:** todavía no emite nada. Se propone que escriba un JSON igual al de E2:
  `{"timestamp": 1731950001.0, "tamano": "mediano", "diametro_mm": 61.1}`.

Como E2 y E3 no mandan id, sus datos se asignan en orden a la fruta más antigua que no
los tenga (cola FIFO).

## Regla de clasificación y cajas

| Estado (E2) | Tamaño (E3) | Acción física | Categoría para E5 |
|---|---|---|---|
| Pasable/marginal | ignorado | Pasa sin servo; se reporta en S1, S2 no habilitado | proceso |
| Mala | ignorado | Pasa sin servo; se reporta en S1, S2 no habilitado | rechazo |
| Buena | Chica (< 58,5 mm) | Sensor 1 → servo 2 | mercado nacional |
| Buena | Mediana (58,5 a < 65 mm) | Sensor 1, luego sensor 2 → servo 1 | exportación |
| Buena | Grande (≥ 65 mm) | Sensor 1, luego sensor 2 → servo 1 | exportación |
| Revisión o faltan datos | — | Pasa sin servo; se reporta en S1, S2 no habilitado | revision_manual |

Equivalencias aceptadas (`normalizar.py`):
- **Buena:** `buen_estado` (E2) o `alta` (contrato E5).
- **Pasable:** `marginalmente_buena`, `media` o `baja`.
- **Mala:** `mal_estado` o `defectos_visibles`.
- **Tamaño:** `chico` o `pequeno` → Chica. Si solo llega el diámetro, se usan los límites
  de E3: < 58,5 mm Chica, < 65 mm Mediana, si no Grande.
- E4 no aplica un umbral de confianza a la clasificación de E2. La confianza se conserva
  como dato informativo; la revisión manual se solicita si E2 indica `Revision` o faltan
  datos necesarios para decidir.

## Arduino (`main.cpp`)

| Pin | Señal |
|---|---|
| D2, D3 | Sensores 1 y 2, activos en LOW |
| D4, D5, D6, D7 | LEDs verde, amarillo, rojo y azul |
| D9, D10 | Señales de los servos 1 y 2 |

- LEDs de ruta: verde = caja 1, amarillo = caja 2, rojo = caja 3; azul = fruta
  detectada y caída estimada. El firmware no tiene sensor de confirmación de caída.
- Un error hace parpadear todos los LEDs. Una decisión E4 de revisión manual o rechazo
  también produce una alerta en el dashboard de E5.
- El E18-D80NK se configura como entrada activa LOW con `INPUT_PULLUP`; verificar que
  la salida de la unidad concreta sea NPN/open-collector antes de cablearla al Uno.
  Nunca aplicar al pin del Arduino el voltaje de alimentación del sensor; compartir
  GND y confirmar el diagrama de conexiones del sensor concreto antes de energizar.
- Los ángulos (90° reposo, 45° desvío) y el tiempo de desvío (400 ms) son provisionales:
  calibrar cada mecanismo sin fruta y sin forzar el brazo antes de mover la cinta.
- Alimentar los MG996R con una fuente externa adecuada para la corriente de ambos
  servos; unir GND de esa fuente con GND del Uno. No alimentar los servos desde el pin
  5 V del Arduino. Cada LED requiere su resistencia en serie.
- El botón fue retirado; los lotes se cierran por cambio de `id_lote` o inactividad.
- Para cargarlo, abre `main.cpp` en Arduino IDE como sketch (renómbralo a `.ino` dentro
  de una carpeta con el mismo nombre), selecciona Arduino Uno R3 y el puerto USB.

## La IA (predicción del lote)

- Cada "bache" es un **lote**. Al cerrarse, se guarda una fila en `datos/historial_lotes.csv`
  con duración, tiempo muerto, frutas por minuto y los porcentajes de marginal, chica,
  mediana y grande.
- La IA es un Random Forest. Mira los 3 lotes anteriores, la pausa y la hora, y en vivo
  también las frutas ya clasificadas del lote actual. Predice esos porcentajes y la
  categoría del lote (Bueno, Regular o Deficiente). Chica y mediana se mantienen
  separadas en los datos aunque compartan la caja física 2.
- **Resultados con datos simulados:** 68 % de acierto al iniciar el lote, 77 % con 20 frutas
  vistas y 80 % con 50. La regla "igual al lote anterior" acierta 66 %.
- `estacion4.py` muestra la predicción cada 10 frutas.
- Cuando haya cientos de lotes reales, se reentrena: `python entrenar.py datos/historial_lotes.csv`.

## Pendiente de confirmar con otras estaciones

1. **E1:** confirmar que asigna un `id_fruta` único y que las mandarinas se registran en el
   mismo orden en que pasan por la cinta.
2. **E2 y E3:** confirmar que envían a E5 con el contrato v3 vigente e incluyen el mismo
   `id_lote`/`id_fruta` que asignó E1.
3. **Equipo:** confirmar que mediana sigue informándose a E5 como `exportacion`, aunque
   comparte la caja física 2 con chica.
4. **E6:** integrar una orden de parada segura cuando E4 informe revisión o error. La
   alternativa de hoy es enviar la fruta a caja 1 y generar alerta en E5.
