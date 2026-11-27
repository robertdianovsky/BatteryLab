// HeaterController.ino  -  relay thermostat + heater energy meter for the HAPS battery heating study
// The original Vyhrevanie.ino was a copy of the battery tester and did not drive a relay.
// This sketch:
//  * thermostat with hysteresis on the cell thermistor (A0) driving a relay (D7)
//  * INA219 on the heater supply -> heater power and energy
//  * failsafes: relay OFF if the sensor reads invalid or the cell exceeds MAX_CELL_C
//  * serial commands (newline terminated):  S20.0 = setpoint [C],  H2.0 = hysteresis band [K],
//    M1 = thermostat on, M0 = heater off
//  * 115200 baud, one line per sample:
//      $HTR,ms,V,mA,W,T_ctrl,relay,setpoint,hyst,fw_Wh,mode
// NOT compile-tested by the author of this revision - build it once in the Arduino IDE.

#include <Wire.h>
#include <Adafruit_INA219.h>
#include <math.h>

Adafruit_INA219 ina219;

// ---------------- user settings ----------------
const unsigned long SAMPLE_MS = 1000;
const int  RELAY_PIN = 7;
const bool RELAY_ACTIVE_LOW = true;    // most cheap relay modules switch ON with a LOW input - check yours
const float MAX_CELL_C = 45.0;         // hard safety limit: relay off above this

float setpointC = 20.0;                // can be changed from the PC app (S command)
float hystK = 2.0;                     // total band: ON below set-h/2, OFF above set+h/2
int   mode = 0;                        // 0 = OFF at power-up (safe), 1 = thermostat. M1 from the app turns it on

// NTC: thermistor between A0 and GND, fixed resistor between 5V and A0 (same check as BatteryLogger)
const float NTC_R25 = 10000.0;
const float NTC_B = 3977.0;
const float NTC_T0 = 298.15;
const int   NTC_PIN = A0;
const float SERIES_R = 10000.0;
// ------------------------------------------------

bool relayOn = false;
double heaterWh = 0.0;
unsigned long lastSample = 0;
float prevP_W = 0.0;
char cmdBuf[24];
byte cmdLen = 0;

float readNTC(int pin, float seriesR) {
  long sum = 0;
  for (int i = 0; i < 16; i++) sum += analogRead(pin);
  float adc = sum / 16.0;
  if (adc < 1.0 || adc > 1022.0) return NAN;
  float rt = seriesR * adc / (1023.0 - adc);
  float tK = 1.0 / (1.0 / NTC_T0 + log(rt / NTC_R25) / NTC_B);
  return tK - 273.15;
}

void setRelay(bool on) {
  relayOn = on;
  digitalWrite(RELAY_PIN, (on ^ RELAY_ACTIVE_LOW) ? HIGH : LOW);
}

void handleCommand(char *c) {
  float v = atof(c + 1);
  switch (c[0]) {
    case 'S': case 's': setpointC = constrain(v, -40.0, MAX_CELL_C - 5.0); break;
    case 'H': case 'h': hystK = constrain(v, 0.2, 10.0); break;
    case 'M': case 'm': mode = (v > 0.5) ? 1 : 0; if (!mode) setRelay(false); break;
    default: Serial.println("# unknown command"); return;
  }
  Serial.print("# set="); Serial.print(setpointC, 1);
  Serial.print(" hyst="); Serial.print(hystK, 1);
  Serial.print(" mode="); Serial.println(mode);
}

void readSerial() {
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\n' || ch == '\r') {
      if (cmdLen > 0) { cmdBuf[cmdLen] = 0; handleCommand(cmdBuf); cmdLen = 0; }
    } else if (cmdLen < sizeof(cmdBuf) - 1) {
      cmdBuf[cmdLen++] = ch;
    }
  }
}

void setup() {
  pinMode(RELAY_PIN, OUTPUT);
  setRelay(false);
  Serial.begin(115200);
  Wire.begin();
  if (!ina219.begin()) {
    while (1) {
      Serial.println("# ERROR: INA219 not found! Heater stays OFF.");
      delay(2000);
    }
  }
  ina219.setCalibration_32V_2A();   // max ~3.2 A with the usual 0.1 ohm shunt - check your heater current
  Serial.println("# HeaterController v1 - fields: ms,V,mA,W,T_ctrl,relay,setpoint,hyst,fw_Wh,mode");
  Serial.println("# mode=0 (OFF) at power-up. Send M1 to enable the thermostat.");
  lastSample = millis();
}

void loop() {
  readSerial();
  unsigned long now = millis();
  if (now - lastSample < SAMPLE_MS) return;
  unsigned long dtMs = now - lastSample;
  lastSample = now;

  float T = readNTC(NTC_PIN, SERIES_R);

  // thermostat + failsafes
  if (mode == 0 || isnan(T) || T >= MAX_CELL_C) {
    setRelay(false);
  } else if (T < setpointC - hystK / 2.0) {
    setRelay(true);
  } else if (T > setpointC + hystK / 2.0) {
    setRelay(false);
  }

  float V = ina219.getBusVoltage_V() + ina219.getShuntVoltage_mV() / 1000.0;
  float I_mA = ina219.getCurrent_mA();
  float P_W = (I_mA > 0 ? I_mA : 0) / 1000.0 * V;
  heaterWh += 0.5 * (P_W + prevP_W) * dtMs / 3600000.0;
  prevP_W = P_W;

  Serial.print("$HTR,");
  Serial.print(now);          Serial.print(',');
  Serial.print(V, 3);         Serial.print(',');
  Serial.print(I_mA, 1);      Serial.print(',');
  Serial.print(P_W, 4);       Serial.print(',');
  Serial.print(T, 2);         Serial.print(',');
  Serial.print(relayOn ? 1 : 0); Serial.print(',');
  Serial.print(setpointC, 1); Serial.print(',');
  Serial.print(hystK, 1);     Serial.print(',');
  Serial.print(heaterWh, 5);  Serial.print(',');
  Serial.println(mode);
}
