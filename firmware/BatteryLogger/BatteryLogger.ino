// BatteryLogger.ino  -  18650 discharge logger for the HAPS battery heating study
// Based on the original Tester.ino. Changes:
//  * 115200 baud, one machine-readable line per sample for the PC app:
//      $BAT,ms,V,mA,W,T_cell,T_aux,fw_mAh,fw_Wh,state
//    state: 0 WAITING, 1 RUNNING, 2 PAUSED (no load), 3 FINISHED, 4 BELOW CUTOFF (load still on!)
//  * fixed sample period (millis scheduling instead of delay + slow printing)
//  * trapezoidal integration, 16x ADC averaging on the thermistor
//  * optional second thermistor on A1 (chamber/ambient)
// The PC app recomputes capacity/energy from raw V, I, t - fw_mAh/fw_Wh are only a cross-check.
// NOT compile-tested by the author of this revision - build it once in the Arduino IDE.

#include <Wire.h>
#include <Adafruit_INA219.h>
#include <math.h>

Adafruit_INA219 ina219;

// ---------------- user settings ----------------
const unsigned long SAMPLE_MS = 1000;      // sample period
const float CUTOFF_V = 3.0;                // software warning threshold (HW-586 does the real cutoff)
const float MIN_CURRENT_MA = 20.0;         // above this = discharging
const unsigned long STOP_DELAY_MS = 5000;  // no current this long after start = FINISHED

// NTC wiring assumed: thermistor between analog pin and GND, fixed resistor between 5V and pin.
// Check: warm the thermistor with your fingers - the reading must go UP. If it goes down,
// the divider is the other way round (swap wires or invert the formula).
const float NTC_R25 = 10000.0;   // thermistor resistance at 25 C
const float NTC_B = 3977.0;      // B constant (check your thermistor's datasheet)
const float NTC_T0 = 298.15;
const int   CELL_NTC_PIN = A0;
const float CELL_SERIES_R = 10000.0;  // measure the real resistor with a multimeter and enter it

#define USE_AUX_NTC 0                 // 1 = second thermistor on A1 (chamber ambient)
const int   AUX_NTC_PIN = A1;
const float AUX_SERIES_R = 10000.0;
// ------------------------------------------------

double energyWh = 0.0;
double capacitymAh = 0.0;
unsigned long lastSample = 0;
unsigned long lowCurrentSince = 0;
bool testStarted = false;
bool testStopped = false;
float prevI_mA = 0.0, prevP_W = 0.0;
bool prevDischarging = false;

float readNTC(int pin, float seriesR) {
  long sum = 0;
  for (int i = 0; i < 16; i++) sum += analogRead(pin);
  float adc = sum / 16.0;
  if (adc < 1.0 || adc > 1022.0) return NAN;          // open / shorted / out of range
  float rt = seriesR * adc / (1023.0 - adc);
  float tK = 1.0 / (1.0 / NTC_T0 + log(rt / NTC_R25) / NTC_B);
  return tK - 273.15;
}

void setup() {
  Serial.begin(115200);
  Wire.begin();
  if (!ina219.begin()) {
    while (1) {
      Serial.println("# ERROR: INA219 not found!");
      delay(2000);
    }
  }
  ina219.setCalibration_32V_2A();
  Serial.println("# BatteryLogger v2 - fields: ms,V,mA,W,T_cell,T_aux,fw_mAh,fw_Wh,state");
  lastSample = millis();
}

void loop() {
  unsigned long now = millis();
  if (now - lastSample < SAMPLE_MS) return;
  unsigned long dtMs = now - lastSample;
  lastSample = now;

  float busV = ina219.getBusVoltage_V();
  float shuntmV = ina219.getShuntVoltage_mV();
  float I_mA = ina219.getCurrent_mA();
  float V = busV + shuntmV / 1000.0;          // voltage on the battery side of the shunt
  float P_W = (I_mA > 0 ? I_mA : 0) / 1000.0 * V;

  float tCell = readNTC(CELL_NTC_PIN, CELL_SERIES_R);
#if USE_AUX_NTC
  float tAux = readNTC(AUX_NTC_PIN, AUX_SERIES_R);
#else
  float tAux = NAN;
#endif

  bool discharging = I_mA > MIN_CURRENT_MA;
  byte state;

  if (!testStopped) {
    if (discharging) {
      testStarted = true;
      lowCurrentSince = 0;
      if (prevDischarging) {                   // trapezoid over the last interval
        double dtH = dtMs / 3600000.0;
        capacitymAh += 0.5 * (I_mA + prevI_mA) * dtH;
        energyWh += 0.5 * (P_W + prevP_W) * dtH;
      }
    } else if (testStarted) {
      if (lowCurrentSince == 0) lowCurrentSince = now;
      if (now - lowCurrentSince >= STOP_DELAY_MS) testStopped = true;
    }
  }

  if (testStopped) state = 3;
  else if (!testStarted) state = 0;
  else if (!discharging) state = 2;
  else if (V <= CUTOFF_V) state = 4;
  else state = 1;

  prevI_mA = I_mA;
  prevP_W = P_W;
  prevDischarging = discharging;

  Serial.print("$BAT,");
  Serial.print(now);            Serial.print(',');
  Serial.print(V, 4);           Serial.print(',');
  Serial.print(I_mA, 2);        Serial.print(',');
  Serial.print(P_W, 4);         Serial.print(',');
  Serial.print(tCell, 2);       Serial.print(',');
  Serial.print(tAux, 2);        Serial.print(',');
  Serial.print(capacitymAh, 3); Serial.print(',');
  Serial.print(energyWh, 5);    Serial.print(',');
  Serial.println(state);
}
