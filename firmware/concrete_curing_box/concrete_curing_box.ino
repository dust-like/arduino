#include <Wire.h>
#include <math.h>
#include <stdlib.h>

namespace Config {
constexpr uint8_t PIN_TEC = 6;
constexpr uint8_t PIN_HEATER = 7;
constexpr uint8_t PIN_FAN = 8;
constexpr uint8_t PIN_HUMIDIFIER = 9;

constexpr uint8_t SHT41_ADDRESS = 0x44;
constexpr unsigned long SENSOR_INTERVAL_MS = 2000;
constexpr unsigned long TELEMETRY_INTERVAL_MS = 2000;
constexpr unsigned long COMMAND_TIMEOUT_MS = 30000;
constexpr unsigned long SENSOR_WARMUP_MS = 1500;

constexpr float DEFAULT_TARGET_TEMP_C = 20.0f;
constexpr float DEFAULT_TARGET_RH = 95.0f;
constexpr float MIN_TARGET_TEMP_C = 5.0f;
constexpr float MAX_TARGET_TEMP_C = 40.0f;
constexpr float MIN_TARGET_RH = 50.0f;
constexpr float MAX_TARGET_RH = 100.0f;
constexpr float TEMP_HEAT_ON_DELTA_C = 0.8f;
constexpr float TEMP_HEAT_OFF_DELTA_C = 0.3f;
constexpr float TEMP_COOL_ON_DELTA_C = 0.8f;
constexpr float TEMP_COOL_OFF_DELTA_C = 0.2f;
constexpr float HUMIDIFY_ON_DELTA_RH = 2.0f;
constexpr float HUMIDIFY_OFF_DELTA_RH = 1.0f;

constexpr bool FAN_DEFAULT_ON = true;
constexpr bool FAILSAFE_FAN_ON = false;
}

enum ControlMode {
  MODE_AUTO = 0,
  MODE_MANUAL = 1
};

struct SensorData {
  float temperatureC = NAN;
  float humidityRH = NAN;
  bool valid = false;
  unsigned long lastReadMs = 0;
};

struct Outputs {
  bool tec = false;
  bool heater = false;
  bool fan = false;
  bool humidifier = false;
};

struct ManualOutputs {
  bool tec = false;
  bool heater = false;
  bool fan = Config::FAN_DEFAULT_ON;
  bool humidifier = false;
};

struct RuntimeState {
  ControlMode mode = MODE_AUTO;
  float targetTempC = Config::DEFAULT_TARGET_TEMP_C;
  float targetRh = Config::DEFAULT_TARGET_RH;
  SensorData sensor;
  Outputs outputs;
  ManualOutputs manualOutputs;
  bool sensorFault = true;
  bool safeLock = false;
  String faultText = "BOOT";
  unsigned long lastTelemetryMs = 0;
  unsigned long lastSensorAttemptMs = 0;
  unsigned long lastCommandMs = 0;
} state;

bool readSht41(SensorData &data) {
  Wire.beginTransmission(Config::SHT41_ADDRESS);
  Wire.write(0xFD);  // High precision measurement, no heater.
  if (Wire.endTransmission() != 0) {
    return false;
  }

  delay(10);

  const uint8_t expectedBytes = 6;
  uint8_t bytesRead = Wire.requestFrom(Config::SHT41_ADDRESS, expectedBytes);
  if (bytesRead != expectedBytes) {
    return false;
  }

  uint8_t raw[6];
  for (uint8_t i = 0; i < expectedBytes; ++i) {
    raw[i] = Wire.read();
  }

  uint16_t rawTemp = (static_cast<uint16_t>(raw[0]) << 8) | raw[1];
  uint16_t rawHum = (static_cast<uint16_t>(raw[3]) << 8) | raw[4];

  data.temperatureC = -45.0f + 175.0f * (static_cast<float>(rawTemp) / 65535.0f);
  data.humidityRH = -6.0f + 125.0f * (static_cast<float>(rawHum) / 65535.0f);
  if (data.humidityRH < 0.0f) {
    data.humidityRH = 0.0f;
  }
  if (data.humidityRH > 100.0f) {
    data.humidityRH = 100.0f;
  }

  data.valid = isfinite(data.temperatureC) && isfinite(data.humidityRH);
  data.lastReadMs = millis();
  return data.valid;
}

void applyOutputs(const Outputs &requested) {
  Outputs safe = requested;

  if (safe.tec && safe.heater) {
    safe.heater = false;
  }

  digitalWrite(Config::PIN_TEC, safe.tec ? HIGH : LOW);
  digitalWrite(Config::PIN_HEATER, safe.heater ? HIGH : LOW);
  digitalWrite(Config::PIN_FAN, safe.fan ? HIGH : LOW);
  digitalWrite(Config::PIN_HUMIDIFIER, safe.humidifier ? HIGH : LOW);

  state.outputs = safe;
}

void clearManualOutputs() {
  state.manualOutputs.tec = false;
  state.manualOutputs.heater = false;
  state.manualOutputs.fan = Config::FAN_DEFAULT_ON;
  state.manualOutputs.humidifier = false;
}

void setSafeOutputs() {
  Outputs safe;
  safe.fan = Config::FAILSAFE_FAN_ON;
  applyOutputs(safe);
}

const char *modeName(ControlMode mode) {
  return mode == MODE_AUTO ? "AUTO" : "MANUAL";
}

void touchControlCommand() {
  state.lastCommandMs = millis();
}

void updateFaultState(bool sensorOk, const char *message) {
  state.sensorFault = !sensorOk;
  state.faultText = message;
  if (!sensorOk) {
    setSafeOutputs();
  }
}

bool parseFloatStrict(const String &text, float &out) {
  if (text.length() == 0) {
    return false;
  }

  char buffer[24];
  size_t length = text.length();
  if (length >= sizeof(buffer)) {
    return false;
  }
  text.toCharArray(buffer, sizeof(buffer));

  char *endPtr = nullptr;
  float value = strtof(buffer, &endPtr);
  if (endPtr == buffer || *endPtr != '\0' || !isfinite(value)) {
    return false;
  }

  out = value;
  return true;
}

bool validateRange(float value, float minValue, float maxValue) {
  return value >= minValue && value <= maxValue;
}

void engageSafeLock() {
  state.safeLock = true;
  clearManualOutputs();
  setSafeOutputs();
  state.faultText = "SAFE_LOCK";
}

void clearSafeLock() {
  state.safeLock = false;
}

void controlAutoMode() {
  if (!state.sensor.valid) {
    updateFaultState(false, "SENSOR_INVALID");
    return;
  }

  Outputs next = state.outputs;
  next.fan = Config::FAN_DEFAULT_ON;

  const float heatOn = state.targetTempC - Config::TEMP_HEAT_ON_DELTA_C;
  const float heatOff = state.targetTempC + Config::TEMP_HEAT_OFF_DELTA_C;
  const float coolOn = state.targetTempC + Config::TEMP_COOL_ON_DELTA_C;
  const float coolOff = state.targetTempC - Config::TEMP_COOL_OFF_DELTA_C;
  const float humidifyOn = state.targetRh - Config::HUMIDIFY_ON_DELTA_RH;
  const float humidifyOff = state.targetRh + Config::HUMIDIFY_OFF_DELTA_RH;

  if (state.sensor.temperatureC <= heatOn) {
    next.heater = true;
    next.tec = false;
  } else if (state.sensor.temperatureC >= heatOff && next.heater) {
    next.heater = false;
  }

  if (state.sensor.temperatureC >= coolOn) {
    next.tec = true;
    next.heater = false;
  } else if (state.sensor.temperatureC <= coolOff && next.tec) {
    next.tec = false;
  }

  if (state.sensor.humidityRH <= humidifyOn) {
    next.humidifier = true;
  } else if (state.sensor.humidityRH >= humidifyOff) {
    next.humidifier = false;
  }

  applyOutputs(next);
  updateFaultState(true, "OK");
}

void controlManualMode() {
  Outputs next;
  next.tec = state.manualOutputs.tec;
  next.heater = state.manualOutputs.heater;
  next.fan = state.manualOutputs.fan;
  next.humidifier = state.manualOutputs.humidifier;
  applyOutputs(next);
  updateFaultState(state.sensor.valid, state.sensor.valid ? "OK" : "SENSOR_INVALID");
}

void evaluateControl() {
  if (state.safeLock) {
    setSafeOutputs();
    if (state.sensor.valid) {
      state.sensorFault = false;
      state.faultText = "SAFE_LOCK";
    }
    return;
  }

  if (state.sensorFault && state.mode == MODE_AUTO) {
    setSafeOutputs();
  }

  if (state.mode == MODE_AUTO) {
    controlAutoMode();
  } else {
    controlManualMode();
  }
}

void publishTelemetry() {
  Serial.print("STATUS;");
  Serial.print("mode=");
  Serial.print(modeName(state.mode));
  Serial.print(";temp=");
  if (state.sensor.valid) {
    Serial.print(state.sensor.temperatureC, 2);
  } else {
    Serial.print("nan");
  }
  Serial.print(";rh=");
  if (state.sensor.valid) {
    Serial.print(state.sensor.humidityRH, 2);
  } else {
    Serial.print("nan");
  }
  Serial.print(";targetTemp=");
  Serial.print(state.targetTempC, 2);
  Serial.print(";targetRh=");
  Serial.print(state.targetRh, 2);
  Serial.print(";tec=");
  Serial.print(state.outputs.tec ? 1 : 0);
  Serial.print(";heater=");
  Serial.print(state.outputs.heater ? 1 : 0);
  Serial.print(";fan=");
  Serial.print(state.outputs.fan ? 1 : 0);
  Serial.print(";humidifier=");
  Serial.print(state.outputs.humidifier ? 1 : 0);
  Serial.print(";sensorOk=");
  Serial.print(state.sensor.valid ? 1 : 0);
  Serial.print(";fault=");
  Serial.println(state.faultText);
}

void sendAck(const String &message) {
  Serial.print("ACK;");
  Serial.println(message);
}

void sendError(const String &message) {
  Serial.print("ERR;");
  Serial.println(message);
}

bool parseBoolToken(const String &value, bool &out) {
  if (value == "1" || value == "ON") {
    out = true;
    return true;
  }
  if (value == "0" || value == "OFF") {
    out = false;
    return true;
  }
  return false;
}

void processSetCommand(const String &payload) {
  int eq = payload.indexOf('=');
  if (eq < 0) {
    sendError("SET_FORMAT");
    return;
  }

  String key = payload.substring(0, eq);
  String value = payload.substring(eq + 1);

  if (key == "MODE") {
    if (value == "AUTO") {
      state.mode = MODE_AUTO;
      clearSafeLock();
      touchControlCommand();
      evaluateControl();
      sendAck("MODE=AUTO");
      return;
    }
    if (value == "MANUAL") {
      state.mode = MODE_MANUAL;
      clearSafeLock();
      touchControlCommand();
      evaluateControl();
      sendAck("MODE=MANUAL");
      return;
    }
    sendError("MODE_VALUE");
    return;
  }

  float parsedValue = 0.0f;
  if (!parseFloatStrict(value, parsedValue)) {
    sendError("SET_VALUE");
    return;
  }

  if (key == "TARGET_TEMP") {
    if (!validateRange(parsedValue, Config::MIN_TARGET_TEMP_C, Config::MAX_TARGET_TEMP_C)) {
      sendError("TARGET_TEMP_RANGE");
      return;
    }
    state.targetTempC = parsedValue;
    clearSafeLock();
    touchControlCommand();
    evaluateControl();
    sendAck("TARGET_TEMP=" + String(state.targetTempC, 2));
    return;
  }

  if (key == "TARGET_RH") {
    if (!validateRange(parsedValue, Config::MIN_TARGET_RH, Config::MAX_TARGET_RH)) {
      sendError("TARGET_RH_RANGE");
      return;
    }
    state.targetRh = parsedValue;
    clearSafeLock();
    touchControlCommand();
    evaluateControl();
    sendAck("TARGET_RH=" + String(state.targetRh, 2));
    return;
  }

  sendError("SET_KEY");
}

void processOutputCommand(const String &payload) {
  if (state.mode != MODE_MANUAL) {
    sendError("MODE_NOT_MANUAL");
    return;
  }

  int eq = payload.indexOf('=');
  if (eq < 0) {
    sendError("OUTPUT_FORMAT");
    return;
  }

  String key = payload.substring(0, eq);
  String value = payload.substring(eq + 1);
  bool boolValue = false;
  if (!parseBoolToken(value, boolValue)) {
    sendError("OUTPUT_VALUE");
    return;
  }

  if (key == "TEC") {
    state.manualOutputs.tec = boolValue;
  } else if (key == "HEATER") {
    state.manualOutputs.heater = boolValue;
  } else if (key == "FAN") {
    state.manualOutputs.fan = boolValue;
  } else if (key == "HUMIDIFIER") {
    state.manualOutputs.humidifier = boolValue;
  } else {
    sendError("OUTPUT_KEY");
    return;
  }

  if (state.manualOutputs.tec && state.manualOutputs.heater) {
    state.manualOutputs.heater = false;
  }

  clearSafeLock();
  touchControlCommand();
  evaluateControl();
  sendAck("OUTPUT_" + key + "=" + String(boolValue ? 1 : 0));
}

void processLine(const String &line) {
  if (line.length() == 0) {
    return;
  }

  int sep = line.indexOf(';');
  String command = sep >= 0 ? line.substring(0, sep) : line;
  String payload = sep >= 0 ? line.substring(sep + 1) : "";

  if (command == "PING") {
    sendAck("PONG");
    return;
  }
  if (command == "GET") {
    publishTelemetry();
    return;
  }
  if (command == "SET") {
    processSetCommand(payload);
    return;
  }
  if (command == "OUTPUT") {
    processOutputCommand(payload);
    return;
  }
  if (command == "SAFE") {
    touchControlCommand();
    engageSafeLock();
    sendAck("SAFE");
    return;
  }

  sendError("UNKNOWN_COMMAND");
}

void readSerialCommands() {
  static String buffer;
  while (Serial.available() > 0) {
    char c = static_cast<char>(Serial.read());
    if (c == '\r') {
      continue;
    }
    if (c == '\n') {
      processLine(buffer);
      buffer = "";
    } else {
      buffer += c;
      if (buffer.length() > 96) {
        buffer = "";
        sendError("LINE_TOO_LONG");
      }
    }
  }
}

void setupPins() {
  pinMode(Config::PIN_TEC, OUTPUT);
  pinMode(Config::PIN_HEATER, OUTPUT);
  pinMode(Config::PIN_FAN, OUTPUT);
  pinMode(Config::PIN_HUMIDIFIER, OUTPUT);
  setSafeOutputs();
}

void setup() {
  setupPins();
  Wire.begin();
  Serial.begin(115200);
  state.lastCommandMs = millis();
  clearManualOutputs();
  delay(Config::SENSOR_WARMUP_MS);
  sendAck("BOOT");
}

void loop() {
  readSerialCommands();

  unsigned long now = millis();

  if (now - state.lastSensorAttemptMs >= Config::SENSOR_INTERVAL_MS) {
    state.lastSensorAttemptMs = now;
    SensorData latest;
    if (readSht41(latest)) {
      state.sensor = latest;
      updateFaultState(true, "OK");
    } else {
      state.sensor.valid = false;
      updateFaultState(false, "SHT41_COMM");
    }
    evaluateControl();
  }

  if (state.mode == MODE_MANUAL && now - state.lastCommandMs > Config::COMMAND_TIMEOUT_MS) {
    state.mode = MODE_AUTO;
    clearSafeLock();
    sendAck("MODE=AUTO_TIMEOUT");
    evaluateControl();
  }

  if (now - state.lastTelemetryMs >= Config::TELEMETRY_INTERVAL_MS) {
    state.lastTelemetryMs = now;
    publishTelemetry();
  }
}
