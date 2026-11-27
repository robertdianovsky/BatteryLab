#include <Wire.h>
#include <Adafruit_INA219.h>
#include <math.h>

Adafruit_INA219 ina219;

// KY-013 NTC thermistor
const int tempPin = A0;
const float RT0 = 10000.0;
const float B = 3977.0;
const float R = 10000.0;
const float T0 = 298.15;

// Battery settings
const float cutoffVoltage = 3.0;
const float minCurrentmA = 20.0;

// Stop after 5 seconds without discharge
const unsigned long stopDelayMs = 5000;

// Results
double energyWh = 0.0;
double capacitymAh = 0.0;

unsigned long lastTime = 0;
unsigned long dischargeTimeMs = 0;
unsigned long lowCurrentSince = 0;

bool testStopped = false;
bool testStarted = false;

void setup() {
  Serial.begin(9600);
  Wire.begin();

  if (!ina219.begin()) {
    Serial.println("ERROR: INA219 not found!");
    while (1) {
      delay(1000);
    }
  }

  ina219.setCalibration_32V_2A();

  lastTime = millis();

  Serial.println("BATTERY DISCHARGE TEST");
  Serial.println("HW-586 cutoff: 3.0 V");
  Serial.println("-------------------------");
}

void loop() {
  unsigned long now = millis();
  unsigned long dtMs = now - lastTime;
  lastTime = now;

  // INA219 readings
  float busVoltage = ina219.getBusVoltage_V();
  float shuntVoltage = ina219.getShuntVoltage_mV();
  float currentmA = ina219.getCurrent_mA();

  float voltage = busVoltage + shuntVoltage / 1000.0;

  float currentA = currentmA / 1000.0;
  float dischargeA = max(0.0f, currentA);
  float powerW = voltage * dischargeA;

  // KY-013 temperature in Celsius only
  int adc = analogRead(tempPin);
  float tempC = NAN;

  if (adc > 0 && adc < 1023) {
    float RT = R * adc / (1023.0 - adc);

    float tempK = 1.0 /
      (1.0 / T0 + log(RT / RT0) / B);

    tempC = tempK - 273.15;
  }

  // Detect discharge
  bool discharging = currentmA > minCurrentmA;

  if (!testStopped) {

    if (discharging) {
      testStarted = true;
      lowCurrentSince = 0;

      if (voltage > cutoffVoltage) {
        double dtHours = dtMs / 3600000.0;

        capacitymAh += currentmA * dtHours;
        energyWh += powerW * dtHours;

        dischargeTimeMs += dtMs;
      } else {
        Serial.println("WARNING: VOLTAGE <= 3.0 V");
        Serial.println("CHECK HW-586 CUTOFF!");
      }
    }

    // Detect HW-586 load shutdown
    else if (testStarted) {
      if (lowCurrentSince == 0) {
        lowCurrentSince = now;
      }

      if (now - lowCurrentSince >= stopDelayMs) {
        testStopped = true;
      }
    }
  }

  // Serial Monitor output
  Serial.println();
  Serial.println("===== BATTERY TEST =====");

  Serial.print("Voltage: ");
  Serial.print(voltage, 3);
  Serial.println(" V");

  Serial.print("Current: ");
  Serial.print(currentA, 4);
  Serial.println(" A");

  Serial.print("Power: ");
  Serial.print(powerW, 4);
  Serial.println(" W");

  Serial.print("Capacity: ");
  Serial.print(capacitymAh, 2);
  Serial.println(" mAh");

  Serial.print("Energy: ");
  Serial.print(energyWh, 5);
  Serial.println(" Wh");

  Serial.print("Temperature: ");
  Serial.print(tempC, 2);
  Serial.println(" C");

  Serial.print("Discharge time: ");
  Serial.print(dischargeTimeMs / 60000.0, 2);
  Serial.println(" min");

  if (testStopped) {
    Serial.println("TEST FINISHED");
    Serial.println("HW-586 LOAD STOPPED");
  }
  else if (!testStarted) {
    Serial.println("WAITING FOR DISCHARGE...");
  }
  else if (!discharging) {
    Serial.println("WAITING FOR LOAD...");
  }
  else {
    Serial.println("TEST RUNNING");
  }

  Serial.println("========================");

  delay(1000);
}