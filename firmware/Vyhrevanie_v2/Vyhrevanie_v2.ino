// Vyhrevanie_v2.ino - original Vyhrevanie.ok.ino with two changes (marked "v2"):
//  1. hysteresis on the thermostat, so the relay doesn't chatter around 25 C
//  2. sensor plausibility limit lowered from -40 C to -80 C, so a cold-soaked cell
//     below -40 C still gets heated. An open/shorted sensor still reads NAN -> heater OFF.
// Serial output format is unchanged (the PC app reads it at 9600 baud).

#include <Wire.h>
#include <Adafruit_INA219.h>
#include <math.h>

Adafruit_INA219 ina219;

// ===== PINS =====
const int NTC_PIN = A0;
const int RELAY_PIN = 7;

// ===== TEMPERATURE LIMIT =====
const float TEMP_LIMIT = 25.0;
const float HYSTERESIS = 1.0;   // v2: total band in K -> ON below 24.5 C, OFF above 25.5 C

// ===== RELAY =====
const int RELAY_ON = LOW;
const int RELAY_OFF = HIGH;

// ===== KY-013 =====
const float R_FIXED = 10000.0;
const float R_NOMINAL = 10000.0;
const float BETA = 3950.0;
const float T_NOMINAL = 25.0;

// ===== VARIABLES =====
bool heating = false;

float energyWh = 0.0;
float previousPower = 0.0;

unsigned long lastTime = 0;
unsigned long lastPrint = 0;

// ===== RELAY CONTROL =====
void setHeating(bool state) {
  heating = state;

  digitalWrite(
    RELAY_PIN,
    state ? RELAY_ON : RELAY_OFF
  );
}

// ===== TEMPERATURE KY-013 =====
float readTemperature() {

  float adc = 0;

  for (int i = 0; i < 20; i++) {
    adc += analogRead(NTC_PIN);
    delay(5);
  }

  adc /= 20.0;

  // Sensor error protection
  if (adc <= 1 || adc >= 1022) {
    return NAN;
  }

  float resistance =
    R_FIXED * adc / (1023.0 - adc);

  float tempK = 1.0 /
    (
      1.0 / (T_NOMINAL + 273.15)
      + log(resistance / R_NOMINAL) / BETA
    );

  return tempK - 273.15;
}

// ===== SETUP =====
void setup() {

  digitalWrite(RELAY_PIN, RELAY_OFF);
  pinMode(RELAY_PIN, OUTPUT);

  Serial.begin(9600);
  Wire.begin();

  setHeating(false);

  // Check INA219
  if (!ina219.begin()) {
    Serial.println("ERROR: INA219 not found!");

    while (1) {
      setHeating(false);
      delay(1000);
    }
  }

  ina219.setCalibration_32V_2A();

  lastTime = millis();

  Serial.println("========================");
  Serial.println("BATTERY HEATING SYSTEM");
  Serial.println("========================");
}

// ===== MAIN LOOP =====
void loop() {

  // Read temperature
  float temperature = readTemperature();

  bool sensorOK =
    !isnan(temperature) &&
    temperature >= -80 &&       // v2: was -40
    temperature <= 100;

  // ===== INA219 MEASUREMENTS =====

  float busVoltage =
    ina219.getBusVoltage_V();

  float shuntVoltage =
    ina219.getShuntVoltage_mV();

  float voltage =
    busVoltage + shuntVoltage / 1000.0;

  float currentA =
    ina219.getCurrent_mA() / 1000.0;

  float powerW = busVoltage * currentA;

  // Remove small negative measurement noise
  if (powerW < 0) {
    powerW = 0;
  }

  // ===== ENERGY Wh =====

  unsigned long now = millis();

  float deltaHours =
    (now - lastTime) / 3600000.0;

  energyWh += previousPower * deltaHours;

  previousPower = powerW;
  lastTime = now;

  // ===== AUTOMATIC HEATING =====

  if (!sensorOK) {

    // Sensor error - heating OFF
    setHeating(false);

  } else if (temperature < TEMP_LIMIT - HYSTERESIS / 2.0) {

    // v2: clearly below the limit - heating ON
    setHeating(true);

  } else if (temperature > TEMP_LIMIT + HYSTERESIS / 2.0) {

    // v2: clearly above the limit - heating OFF
    setHeating(false);
  }
  // v2: inside the band the relay keeps its current state

  // ===== SERIAL MONITOR =====

  if (now - lastPrint >= 1000) {

    lastPrint = now;

    Serial.println();
    Serial.println("========================");

    Serial.print("Temperature: ");

    if (sensorOK) {
      Serial.print(temperature, 2);
      Serial.println(" C");
    } else {
      Serial.println("SENSOR ERROR");
    }

    Serial.print("Voltage: ");
    Serial.print(voltage, 2);
    Serial.println(" V");

    Serial.print("Current: ");
    Serial.print(currentA, 3);
    Serial.println(" A");

    Serial.print("Power: ");
    Serial.print(powerW, 3);
    Serial.println(" W");

    Serial.print("Energy: ");
    Serial.print(energyWh, 6);
    Serial.println(" Wh");

    Serial.print("Relay: ");

    if (heating) {
      Serial.println("ON - HEATING");
    } else {
      Serial.println("OFF");
    }

    Serial.println("========================");
  }

  delay(100);
}
