#include <Arduino.h>
#include <Servo.h>
#include <string.h>

// E4: dos sensores secuenciales, dos servos y cuatro indicadores LED.
// E1/E2/E3 y la decision se ejecutan en la laptop; aqui solo se detecta y desvía.
//
// PC -> Arduino: D1G/D1E (caja 1, servo 2), D2Y/D2E (caja 2, servo 1),
//                P1- (pasar sensor 1), P1S (pasar sensor 1 y habilitar S2),
//                P2R/P2E (pasar sensor 2), ERR, P
// Arduino -> PC: S1/S2, PENDIENTE D..., OK D... (servo fisico), FIN D..., LISTO, ERROR ...
//
// Entradas activas en LOW: supuesto para E18-D80NK NPN. Confirmar la variante
// electrica antes de conectar sus salidas al Uno.

const byte PIN_SENSOR_1 = 2;
const byte PIN_SENSOR_2 = 3;
const byte PIN_LED_VERDE = 4;
const byte PIN_LED_AMARILLO = 5;
const byte PIN_LED_ROJO = 6;
const byte PIN_LED_AZUL = 7;
const byte PIN_SERVO_1 = 9;
const byte PIN_SERVO_2 = 10;

const byte NIVEL_FRUTA_PRESENTE = LOW;
const unsigned long REBOTE_SENSOR_MS = 25;
const unsigned long RETARDO_SERVO_MS = 500;

// Ajustes provisionales: calibrar sin fruta y sin forzar la mecanica.
const int ANGULO_REPOSO_1 = 179;
const int ANGULO_DESVIO_1 = 40;
const int ANGULO_REPOSO_2 = 1;
const int ANGULO_DESVIO_2 = 120;
const unsigned long TIEMPO_DESVIO_MS = 400;
const unsigned long TIEMPO_LED_MS = 350;
const unsigned long TIEMPO_AZUL_MS = 250;
const unsigned long TIEMPO_ERROR_MS = 3000;
const size_t MAX_LONGITUD_ORDEN = 20;

Servo servo1;
Servo servo2;

char linea[MAX_LONGITUD_ORDEN + 1];
size_t longitudLinea = 0;
bool ordenDemasiadoLarga = false;

bool lecturaCruda[2] = {HIGH, HIGH};
bool lecturaEstable[2] = {HIGH, HIGH};
unsigned long ultimoCambio[2] = {0, 0};
bool sensor2Armado = false;

bool servoOcupado[2] = {false, false};
unsigned long finDesvio[2] = {0, 0};
char colorAlTerminar[2] = {'-', '-'};
bool errorAlTerminar[2] = {false, false};
bool desvioPendiente[2] = {false, false};
unsigned long momentoDesvioPendiente[2] = {0, 0};
char colorDesvioPendiente[2] = {'-', '-'};
bool errorDesvioPendiente[2] = {false, false};

char colorActual = '-';
unsigned long finColor = 0;
unsigned long finAzul = 0;
unsigned long finError = 0;

void armarSensor2();

bool vigente(unsigned long fin) {
  return fin != 0 && (long)(millis() - fin) < 0;
}

void avisarError() {
  finError = millis() + TIEMPO_ERROR_MS;
}

void mostrarResultado(char color, bool error) {
  colorActual = color;
  finColor = color == '-' ? 0 : millis() + TIEMPO_LED_MS;
  finAzul = millis() + TIEMPO_AZUL_MS;
  if (error) avisarError();
}

void actualizarLeds() {
  bool verde = false;
  bool amarillo = false;
  bool rojo = false;
  bool azul = false;

  if (vigente(finError)) {
    bool encendidos = ((millis() / 200) % 2) == 0;
    verde = amarillo = rojo = azul = encendidos;
  } else {
    verde = colorActual == 'G' && vigente(finColor);
    amarillo = colorActual == 'Y' && vigente(finColor);
    rojo = colorActual == 'R' && vigente(finColor);
    azul = vigente(finAzul);
  }

  digitalWrite(PIN_LED_VERDE, verde ? HIGH : LOW);
  digitalWrite(PIN_LED_AMARILLO, amarillo ? HIGH : LOW);
  digitalWrite(PIN_LED_ROJO, rojo ? HIGH : LOW);
  digitalWrite(PIN_LED_AZUL, azul ? HIGH : LOW);
}

void iniciarDesvio(byte indice, char color, bool error) {
  if (servoOcupado[indice]) {
    Serial.print(F("ERROR SERVO"));
    Serial.println(indice + 1);
    avisarError();
    return;
  }

  Servo &servo = indice == 0 ? servo1 : servo2;
  int angulo = indice == 0 ? ANGULO_DESVIO_1 : ANGULO_DESVIO_2;
  servo.write(angulo);
  servoOcupado[indice] = true;
  finDesvio[indice] = millis() + TIEMPO_DESVIO_MS;
  colorAlTerminar[indice] = color;
  errorAlTerminar[indice] = error;
  Serial.print(F("OK D"));
  Serial.println(indice + 1);
}

void programarDesvio(byte indice, char color, bool error) {
  if (servoOcupado[indice] || desvioPendiente[indice]) {
    Serial.print(F("ERROR SERVO"));
    Serial.print(indice + 1);
    Serial.println(F(" OCUPADO"));
    avisarError();
    return;
  }

  desvioPendiente[indice] = true;
  momentoDesvioPendiente[indice] = millis() + RETARDO_SERVO_MS;
  colorDesvioPendiente[indice] = color;
  errorDesvioPendiente[indice] = error;
  Serial.print(F("PENDIENTE D"));
  Serial.println(indice + 1);
}

void actualizarDesviosPendientes() {
  for (byte i = 0; i < 2; i++) {
    if (!desvioPendiente[i] ||
        (long)(millis() - momentoDesvioPendiente[i]) < 0) continue;

    char color = colorDesvioPendiente[i];
    bool error = errorDesvioPendiente[i];
    desvioPendiente[i] = false;
    iniciarDesvio(i, color, error);
  }
}

void actualizarServos() {
  for (byte i = 0; i < 2; i++) {
    if (!servoOcupado[i] || vigente(finDesvio[i])) continue;

    Servo &servo = i == 0 ? servo1 : servo2;
    int reposo = i == 0 ? ANGULO_REPOSO_1 : ANGULO_REPOSO_2;
    servo.write(reposo);
    servoOcupado[i] = false;
    mostrarResultado(colorAlTerminar[i], errorAlTerminar[i]);
    Serial.print(F("FIN D"));
    Serial.println(i + 1);
  }
}

void procesarOrden(const char* orden) {
  if (orden[0] == '\0') return;

  if (strcmp(orden, "P") == 0) {
    Serial.println(F("PONG"));
  } else if (strcmp(orden, "ERR") == 0) {
    avisarError();
    Serial.println(F("OK ERR"));
  } else if (strcmp(orden, "P1-") == 0) {
    Serial.println(F("OK P1"));
  } else if (strcmp(orden, "P1S") == 0) {
    armarSensor2();
    Serial.println(F("OK P1"));
  } else if (strcmp(orden, "P2R") == 0 || strcmp(orden, "P2E") == 0) {
    bool error = orden[2] == 'E';
    mostrarResultado('R', error);
    Serial.println(F("OK P2"));
  } else if (strcmp(orden, "D1G") == 0 || strcmp(orden, "D1E") == 0) {
    bool error = orden[2] == 'E';
    programarDesvio(1, error ? '-' : 'G', error);
  } else if (strcmp(orden, "D2Y") == 0 || strcmp(orden, "D2E") == 0) {
    bool error = orden[2] == 'E';
    programarDesvio(0, error ? '-' : 'Y', error);
  } else {
    avisarError();
    Serial.print(F("ERROR ORDEN "));
    Serial.println(orden);
  }
}

void leerSerial() {
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\n') {
      if (ordenDemasiadoLarga) {
        avisarError();
        Serial.println(F("ERROR ORDEN LARGA"));
      } else {
        linea[longitudLinea] = '\0';
        procesarOrden(linea);
      }
      longitudLinea = 0;
      ordenDemasiadoLarga = false;
    } else if (c != '\r' && !ordenDemasiadoLarga) {
      if (longitudLinea < MAX_LONGITUD_ORDEN) {
        linea[longitudLinea++] = c;
      } else {
        ordenDemasiadoLarga = true;
      }
    }
  }
}

void armarSensor2() {
  if (sensor2Armado) return;

  sensor2Armado = true;
  lecturaCruda[1] = digitalRead(PIN_SENSOR_2);
  lecturaEstable[1] = lecturaCruda[1] == NIVEL_FRUTA_PRESENTE ? HIGH : lecturaCruda[1];
  ultimoCambio[1] = millis();
}

void revisarSensor(byte indice, byte pin) {
  if (indice == 1 && !sensor2Armado) return;

  bool lectura = digitalRead(pin);
  unsigned long ahora = millis();

  if (lectura != lecturaCruda[indice]) {
    lecturaCruda[indice] = lectura;
    ultimoCambio[indice] = ahora;
  }
  if (lectura != lecturaEstable[indice] &&
      ahora - ultimoCambio[indice] >= REBOTE_SENSOR_MS) {
    lecturaEstable[indice] = lectura;
    if (lecturaEstable[indice] == NIVEL_FRUTA_PRESENTE) {
      Serial.println(indice == 0 ? F("S1") : F("S2"));
      if (indice == 1) sensor2Armado = false;
    }
  }
}

void setup() {
  pinMode(PIN_SENSOR_1, INPUT_PULLUP);
  pinMode(PIN_SENSOR_2, INPUT_PULLUP);
  pinMode(PIN_LED_VERDE, OUTPUT);
  pinMode(PIN_LED_AMARILLO, OUTPUT);
  pinMode(PIN_LED_ROJO, OUTPUT);
  pinMode(PIN_LED_AZUL, OUTPUT);

  servo1.attach(PIN_SERVO_1);
  servo2.attach(PIN_SERVO_2);
  servo1.write(ANGULO_REPOSO_1);
  servo2.write(ANGULO_REPOSO_2);

  Serial.begin(9600);
  Serial.println(F("LISTO"));
}

void loop() {
  leerSerial();
  revisarSensor(0, PIN_SENSOR_1);
  revisarSensor(1, PIN_SENSOR_2);
  actualizarDesviosPendientes();
  actualizarServos();
  actualizarLeds();
}
