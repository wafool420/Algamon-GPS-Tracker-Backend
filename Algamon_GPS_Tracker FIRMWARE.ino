
#include <Arduino.h>
#include <esp_random.h>
#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Preferences.h>
#include <PPP.h>
#include <Network.h>
#include <NetworkClientSecure.h>
#include <TinyGPSPlus.h>
#include <SPI.h>
#include <SD.h>
#include <time.h>
#include <ArduinoJson.h>

// =============================================
// GPS TRACKER
// ESP32 + A7670C + NEO-M8N + MICROSD
// Offline GPS logging and automatic recovery
// =============================================

#define MODEM_APN "internet"
#define MODEM_TX 17
#define MODEM_RX 16
#define PEN_PIN 25  // HIGH = modem disabled, LOW = enabled

#define CAR_SENSE 34
#define BATTERY_SENSE 35

void pollPower();
void uploadPowerEvents();
bool powerUploadDue();

#define GPS_RX 13
#define GPS_BAUD 9600

#define SD_CS   5
#define SD_MOSI 23
#define SD_MISO 19
#define SD_SCK  18

const char* SERVER_HOST = "api.testingkurt.site";
const char* GPS_PATH = "/api/gps/";
const char* STATUS_PATH = "/api/gps/status/";

const char* PAIR_PATH = "/api/gps/pairing/poll/";
// Unique per unit. Print privately on the pairing label; never log or reuse.
const char PAIRING_SECRET[] = "754C8F2F10953F903540684A5506AE66";
const uint32_t PAIR_INTERVAL_MS = 10000;
const uint32_t MANUAL_FALLBACK_MS = 60000;
uint32_t lastPair = 0, unpairedSince = 0;
bool fallbackAttempted = false;
const char* QUEUE_FILE = "/gps_queue.txt";

const uint32_t GPS_INTERVAL_MS = 10000;
const uint32_t STATUS_INTERVAL_MS = 30000;
const uint32_t REPLAY_INTERVAL_MS = 5000;
const uint32_t LTE_CHECK_MS = 15000;
const uint32_t PPP_GRACE_MS = 30000;
const uint32_t UNKNOWN_RETRY_MS = 300000; // 5 min if CMUX unavailable
const uint32_t MODEM_OFF_MS = 5000;
const uint32_t MODEM_BOOT_MS = 12000;
const uint32_t GPS_MAX_AGE_MS = 5000;
const uint32_t PORTAL_SETUP_MS = 300000;
const uint32_t PORTAL_MAX_SECONDS = 300;
const uint32_t PORTAL_NO_CLIENT_MS = 60000;
const uint32_t PORTAL_IDLE_MS = 120000;
const uint32_t PORTAL_DISCONNECT_MS = 15000;
const uint32_t PORTAL_RESPONSE_GRACE_MS = 1500;
uint32_t portalLastActivity = 0;
uint32_t portalDisconnectedAt = 0;
uint32_t portalCloseRequestedAt = 0;
bool portalHadClient = false;
bool portalCloseRequested = false;
uint32_t portalDurationMs = PORTAL_SETUP_MS;
uint8_t portalClients = 0;
// Preserve the existing NVS namespace to retain device key and queue offsets.
const char* STORAGE_NAMESPACE = "algamon";

const int REPLAY_BATCH_SIZE = 3;

HardwareSerial GPSserial(2);
TinyGPSPlus gps;

WebServer server(80);
DNSServer dns;
Preferences preferences;

String deviceID;
String deviceKey;
String apName;
String remotePassword;
String portalFormToken;
uint32_t lastPortalCommand = 0;
uint32_t openedPortalCommand = 0;
uint32_t portalStarted = 0;
bool portalActive = false;
bool remotePortal = false;
bool recoveryPortal = false;
// Change for each physical tracker; print on its private recovery label.
const char RECOVERY_PASSWORD[] = "GPS-973DBEAC86334ED5";
static_assert(sizeof(RECOVERY_PASSWORD) >= 9 && sizeof(RECOVERY_PASSWORD) <= 64, "Wi-Fi password must be 8-63 characters");
uint8_t invalidKeyCount = 0;
bool keyRejected = false;
bool recoveryAttempted = false;
uint32_t recoveryClosedAt = 0;
const uint32_t RECOVERY_RETRY_MS = 5000;
const uint32_t RECOVERY_COOLDOWN_MS = 300000;

bool portalRoutesRegistered = false;
void servicePortal();

bool cellularReady = false;
bool clockReady = false;
bool sdReady = false;
bool restartRequested = false;

uint32_t queueOffset = 0;
uint32_t recoveryUntilOffset = 0;

uint32_t lastGPS = 0;
uint32_t lastStatus = 0;
uint32_t lastReplay = 0;
uint32_t offlineSince = 0;
uint32_t lastLTECheck = 0;
uint32_t lastClockRetry = 0;
uint32_t registeredNoPPPSince = 0;
uint32_t unknownSince = 0;
bool pppInitialized = false;
bool cmuxReady = false;
int lteRegistration = -1;
uint8_t consecutiveATFailures = 0;
RTC_DATA_ATTR uint8_t recoveryBoots = 0;

// Bounded RAM startup log queue. No Wi-Fi diagnostic portal or SD writes.
// Messages are sent to the existing Django /api/gps/logs/ endpoint
// after PPP, HTTPS clock synchronization and device authentication work.
const char* LOG_PATH = "/api/gps/logs/";
const uint8_t STARTUP_LOG_CAPACITY = 18;
struct StartupEvent {
  char level[8];
  char event[32];
  char message[104];
  uint32_t uptime;
};
StartupEvent startupEvents[STARTUP_LOG_CAPACITY];
uint8_t startupLogCount = 0;
uint8_t startupLogNext = 0;
uint32_t lastLogUploadAttempt = 0;
const uint32_t LOG_RETRY_MS = 15000;

void recordStartupEvent(const char* level, const char* event, const String& message) {
  if (startupLogCount >= STARTUP_LOG_CAPACITY) {
    // Keep the oldest unsent event; drop newer events if RAM queue fills.
    Serial.println("[DIAG] Startup log queue full; event dropped");
    return;
  }
  StartupEvent& item = startupEvents[startupLogCount++];
  snprintf(item.level, sizeof(item.level), "%s", level);
  snprintf(item.event, sizeof(item.event), "%s", event);
  snprintf(item.message, sizeof(item.message), "%s", message.c_str());
  item.uptime = millis();
}

// Preserve the existing diagnostic call sites with minimal changes.
void diagLog(const String& message) {
  const char* level = message.indexOf("FAILED") >= 0 ? "ERROR" : "INFO";
  const char* event = "STARTUP";
  if (message.startsWith("[SD]")) event = "SD_INIT";
  else if (message.startsWith("[PPP]")) event = "PPP_STATUS";
  else if (message.startsWith("[LTE]")) event = "LTE_STATUS";
  else if (message.startsWith("[PEN]")) event = "MODEM_PEN";
  else if (message.startsWith("[MODEM]")) event = "MODEM_START";
  else if (message.startsWith("[SYSTEM]")) event = "SYSTEM_STATUS";
  recordStartupEvent(level, event, message);
}

String jsonEscapeLog(const char* input) {
  String result;
  result.reserve(strlen(input) + 12);
  for (const char* c = input; *c; ++c) {
    if (*c == '"' || *c == '\\') { result += '\\'; result += *c; }
    else if (*c == '\n') result += "\\n";
    else if (*c == '\r') result += "\\r";
    else if ((uint8_t)*c >= 32) result += *c;
  }
  return result;
}

// =============================================
// LET'S ENCRYPT ROOT CERTIFICATE
// =============================================

const char* ROOT_CA = R"EOF(
-----BEGIN CERTIFICATE-----
MIIFazCCA1OgAwIBAgIRAIIQz7DSQONZRGPgu2OCiwAwDQYJKoZIhvcNAQELBQAw
TzELMAkGA1UEBhMCVVMxKTAnBgNVBAoTIEludGVybmV0IFNlY3VyaXR5IFJlc2Vh
cmNoIEdyb3VwMRUwEwYDVQQDEwxJU1JHIFJvb3QgWDEwHhcNMTUwNjA0MTEwNDM4
WhcNMzUwNjA0MTEwNDM4WjBPMQswCQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJu
ZXQgU2VjdXJpdHkgUmVzZWFyY2ggR3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBY
MTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAK3oJHP0FDfzm54rVygc
h77ct984kIxuPOZXoHj3dcKi/vVqbvYATyjb3miGbESTtrFj/RQSa78f0uoxmyF+
0TM8ukj13Xnfs7j/EvEhmkvBioZxaUpmZmyPfjxwv60pIgbz5MDmgK7iS4+3mX6U
A5/TR5d8mUgjU+g4rk8Kb4Mu0UlXjIB0ttov0DiNewNwIRt18jA8+o+u3dpjq+sW
T8KOEUt+zwvo/7V3LvSye0rgTBIlDHCNAymg4VMk7BPZ7hm/ELNKjD+Jo2FR3qyH
B5T0Y3HsLuJvW5iB4YlcNHlsdu87kGJ55tukmi8mxdAQ4Q7e2RCOFvu396j3x+UC
B5iPNgiV5+I3lg02dZ77DnKxHZu8A/lJBdiB3QW0KtZB6awBdpUKD9jf1b0SHzUv
KBds0pjBqAlkd25HN7rOrFleaJ1/ctaJxQZBKT5ZPt0m9STJEadao0xAH0ahmbWn
OlFuhjuefXKnEgV4We0+UXgVCwOPjdAvBbI+e0ocS3MFEvzG6uBQE3xDk3SzynTn
jh8BCNAw1FtxNrQHusEwMFxIt4I7mKZ9YIqioymCzLq9gwQbooMDQaHWBfEbwrbw
qHyGO0aoSCqI3Haadr8faqU9GY/rOPNk3sgrDQoo//fb4hVC1CLQJ13hef4Y53CI
rU7m2Ys6xt0nUW7/vGT1M0NPAgMBAAGjQjBAMA4GA1UdDwEB/wQEAwIBBjAPBgNV
HRMBAf8EBTADAQH/MB0GA1UdDgQWBBR5tFnme7bl5AFzgAiIyBpY9umbbjANBgkq
hkiG9w0BAQsFAAOCAgEAVR9YqbyyqFDQDLHYGmkgJykIrGF1XIpu+ILlaS/V9lZL
ubhzEFnTIZd+50xx+7LSYK05qAvqFyFWhfFQDlnrzuBZ6brJFe+GnY+EgPbk6ZGQ
3BebYhtF8GaV0nxvwuo77x/Py9auJ/GpsMiu/X1+mvoiBOv/2X/qkSsisRcOj/KK
NFtY2PwByVS5uCbMiogziUwthDyC3+6WVwW6LLv3xLfHTjuCvjHIInNzktHCgKQ5
ORAzI4JMPJ+GslWYHb4phowim57iaztXOoJwTdwJx4nLCgdNbOhdjsnvzqvHu7Ur
TkXWStAmzOVyyghqpZXjFaH3pO3JLF+l+/+sKAIuvtd7u+Nxe5AW0wdeRlN8NwdC
jNPElpzVmbUq4JUagEiuTDkHzsxHpFKVK7q4+63SM1N95R1NbdWhscdCb+ZAJzVc
oyi3B43njTOQ5yOf+1CceWxG1bQVs5ZufpsMljq4Ui0/1lvh+wjChP4kqKOJ2qxq
4RgqsahDYVvTH9w7jXbyLeiNdd8XM2w9U/t7y0Ff/9yi0GE44Za4rF2LN9d11TPA
mRGunUHBcnWEvgJBQl9nJEiU0Zsnvgc/ubhPgXRR4Xq37Z0j4r7g1SgEEzwxA57d
emyPxgcYxn/eR44/KJ4EBs+lVDR3veyJm+kXQ99b21/+jh5Xos1AnX5iItreGCc=
-----END CERTIFICATE-----
)EOF";

// =============================================
// GPS FUNCTIONS
// =============================================

void readGPS() {
  while (GPSserial.available()) {
    gps.encode(GPSserial.read());
  }
}

int satelliteCount() {
  return gps.satellites.isValid()
    ? gps.satellites.value() : 0;
}

bool hasValidGPS() {
  return gps.location.isValid() &&
         gps.location.age() < GPS_MAX_AGE_MS &&
         gps.satellites.isValid() &&
         gps.satellites.value() >= 4;
}

String gpsTimestamp() {
  if (!gps.date.isValid() ||
      !gps.time.isValid() ||
      gps.date.year() < 2024) {
    return "";
  }

  char buffer[32];
  snprintf(
    buffer, sizeof(buffer),
    "%04d-%02d-%02dT%02d:%02d:%02dZ",
    gps.date.year(),
    gps.date.month(),
    gps.date.day(),
    gps.time.hour(),
    gps.time.minute(),
    gps.time.second()
  );

  return String(buffer);
}

String buildGPSPayload() {
  if (!hasValidGPS()) return "";

  String timestamp = gpsTimestamp();
  if (timestamp.isEmpty()) return "";

  String json = "{\"latitude\":";
  json += String(gps.location.lat(), 6);

  json += ",\"longitude\":";
  json += String(gps.location.lng(), 6);

  json += ",\"satellites\":";
  json += String(satelliteCount());

  if (gps.hdop.isValid()) {
    json += ",\"hdop\":";
    json += String(gps.hdop.hdop(), 2);
  }

  if (gps.speed.isValid()) {
    json += ",\"speed\":";
    json += String(gps.speed.kmph(), 2);
  }

  json += ",\"recorded_at\":\"";
  json += timestamp;
  json += "\"}";

  return json;
}

// =============================================
// DEVICE ID AND KEY
// =============================================

String generateDeviceID() {
  char buffer[32];

  snprintf(
    buffer, sizeof(buffer),
    "ALG-GPS-%012llX",
    (unsigned long long)ESP.getEfuseMac()
  );

  return String(buffer);
}

void loadDeviceKey() {
  preferences.begin(STORAGE_NAMESPACE, true);
  deviceKey = preferences.getString("deviceKey", "");
  preferences.end();

  Serial.println(
    deviceKey.isEmpty()
      ? "[DEVICE] No saved key"
      : "[DEVICE] Key loaded"
  );
}

// =============================================
// CAPTIVE PORTAL
// =============================================

void showPortal() {
  Serial.println("[PORTAL] HTTP GET / received");
  portalLastActivity = millis();
  String html = R"HTML(
<!DOCTYPE html>
<html>
<head>
<meta name="viewport"
content="width=device-width,initial-scale=1">
<title>GPS Tracker Setup</title>
<style>
body {
  font-family:Arial;
  background:#f1f5f9;
  padding:20px;
  color:#172033;
}
.card {
  max-width:420px;
  margin:30px auto;
  background:white;
  padding:25px;
  border-radius:15px;
}
input {
  width:100%;
  box-sizing:border-box;
  padding:12px;
  margin:10px 0;
  border:1px solid #cbd5e1;
  border-radius:8px;
}
button {
  background:#2563eb;
  color:white;
  padding:12px;
  border:0;
  border-radius:8px;
}
</style>
</head>
<body>
<div class="card">
<h2>GPS Tracker</h2>
<p>Device ID</p>
<input id="id" readonly value=")HTML";

  html += deviceID;

  html += R"HTML(">
<button onclick="copyID()">Copy ID</button>
<form method="POST" action="/save">
<input type="hidden" name="portal_token" value=")HTML";
  html += portalFormToken;
  html += R"HTML(">
<p>Device Key</p>
<input type="password" name="key"
maxlength="256" placeholder="Paste device key">
<p>Leave blank to keep existing key.</p>
<p><strong>Saving the device key will turn off this portal and restart the GPS tracker.</strong> Your phone will disconnect from this Wi-Fi network.</p>
<button type="submit">Save Device Key</button>
</form>
<hr>
<form method="POST" action="/close" onsubmit="return confirm('Close the portal and disconnect Wi-Fi?');">
<input type="hidden" name="portal_token" value=")HTML";
  html += portalFormToken;
  html += R"HTML(">
<button type="submit" style="background:#475569">Close Portal</button>
</form>
<p>Portal closes automatically after 60 seconds without a connection, 2 minutes without configuration activity, or 15 seconds after the last Wi-Fi client disconnects. The session also has a maximum duration.</p>
</div>
<script>
function copyID(){
 const x=document.getElementById('id');
 x.select();
 document.execCommand('copy');
}
</script>
</body>
</html>
)HTML";

  server.sendHeader("Cache-Control", "no-store");
  server.sendHeader("X-Frame-Options", "DENY");
  server.send(200, "text/html", html);
}

void saveDeviceKey() {
  if (portalFormToken.isEmpty() || server.arg("portal_token") != portalFormToken) {
    server.send(403, "text/plain", "Invalid session. Reopen http://192.168.4.1/ and try again.");
    return;
  }
  portalLastActivity = millis();
  String key = server.arg("key");
  key.trim();

  if (key.length() > 256 ||
      key.indexOf('\r') >= 0 ||
      key.indexOf('\n') >= 0) {
    server.send(400, "text/plain", "Invalid key");
    return;
  }

  if (key.isEmpty() && (deviceKey.isEmpty() || recoveryPortal)) {
    server.send(400, "text/plain", "Key required");
    return;
  }

  if (!key.isEmpty()) {
    if (!preferences.begin(STORAGE_NAMESPACE, false)) {
      server.send(500, "text/plain", "Could not open device storage. Portal remains open.");
      return;
    }
    size_t written = preferences.putString("deviceKey", key);
    preferences.end();
    if (written != key.length()) {
      server.send(500, "text/plain", "Could not save device key. Portal remains open.");
      return;
    }
  }

  server.send(
    200,
    "text/html",
    "<h2>Saved!</h2><p>The configuration portal will turn off now and the GPS tracker will restart. Your phone will disconnect from Wi-Fi.</p>"
  );

  restartRequested = true;
  portalCloseRequested = true;
  portalCloseRequestedAt = millis();
}

void requestPortalClose() {
  if (portalFormToken.isEmpty() || server.arg("portal_token") != portalFormToken) {
    server.send(403, "text/plain", "Invalid session. Reopen http://192.168.4.1/ and try again.");
    return;
  }
  server.send(200, "text/html", "<h2>Portal closing</h2><p>Wi-Fi will disconnect and the tracker will resume normal operation.</p>");
  portalCloseRequested = true;
  portalCloseRequestedAt = millis();
}

void redirectPortal() {
  server.sendHeader(
    "Location",
    "http://192.168.4.1/",
    true
  );

  server.send(302, "text/plain", "Redirecting");
}

bool startPortal(bool remote, bool recovery = false) {
  if (portalActive || (!remote && !recovery && !deviceKey.isEmpty())) return false;
  recoveryPortal = recovery;
  remotePortal = remote;
  apName = "GPS-SETUP-" + deviceID.substring(deviceID.length() - 6);
  // A new SSID prevents Android reusing the previous session password.
  if (remote) apName += "-" + String(lastPortalCommand);
  else {
    portalDurationMs = PORTAL_SETUP_MS;
    if (recovery) apName = "GPS-RECOVERY-" + deviceID.substring(deviceID.length() - 6);
  }
  WiFi.mode(WIFI_AP);
  WiFi.setSleep(false);
  if (!WiFi.softAPConfig(IPAddress(192,168,4,1), IPAddress(192,168,4,1), IPAddress(255,255,255,0)) ||
      !WiFi.softAP(apName.c_str(), remote ? remotePassword.c_str() : RECOVERY_PASSWORD, 6, 0, 2)) {
    WiFi.mode(WIFI_OFF);
    remotePortal = false;
    recoveryPortal = false;
    return false;
  }
  char token[33];
  snprintf(token, sizeof(token), "%08lx%08lx%08lx%08lx",
           (unsigned long)esp_random(), (unsigned long)esp_random(),
           (unsigned long)esp_random(), (unsigned long)esp_random());
  portalFormToken = token;
  dns.start(53, "*", IPAddress(192,168,4,1));
  if (!portalRoutesRegistered) {
    server.on("/", HTTP_GET, showPortal);
    server.on("/save", HTTP_POST, saveDeviceKey);
    server.on("/close", HTTP_POST, requestPortalClose);
    server.onNotFound(redirectPortal);
    portalRoutesRegistered = true;
  }
  server.begin();
  portalStarted = millis();
  portalActive = true;
  portalClients = 0;
  portalHadClient = false;
  portalCloseRequested = false;
  portalLastActivity = portalStarted;
  portalDisconnectedAt = portalStarted;
  Serial.printf("[PORTAL] Open for %lu seconds: %s\n", (unsigned long)(portalDurationMs / 1000), apName.c_str());
  Serial.print("[PORTAL] AP IP: ");
  Serial.println(WiFi.softAPIP());
  return true;
}

void stopPortal(const char* reason) {
  if (recoveryPortal) {
    recoveryAttempted = true;
    recoveryClosedAt = millis();
  }
  recoveryPortal = false;
  server.stop();
  dns.stop();
  WiFi.softAPdisconnect(true);
  WiFi.mode(WIFI_OFF);
  portalActive = false;
  remotePortal = false;
  remotePassword = "";
  portalFormToken = "";
  portalCloseRequested = false;
  portalClients = 0;
  lastStatus = millis() - STATUS_INTERVAL_MS;
  Serial.printf("[PORTAL] Closed: %s\n", reason);
}

void servicePortal() {
  if (!portalActive) return;
  uint32_t now = millis();
  // Allow the browser to receive the final response before disabling Wi-Fi.
  if (portalCloseRequested) {
    if (now - portalCloseRequestedAt >= PORTAL_RESPONSE_GRACE_MS) {
      stopPortal(restartRequested ? "key saved" : "manual close");
      if (restartRequested) ESP.restart();
    }
    return;
  }
  if (now - portalStarted >= portalDurationMs) {
    stopPortal("maximum session duration");
    return;
  }
  uint8_t clients = WiFi.softAPgetStationNum();
  if (clients != portalClients) {
    if (clients > 0 && portalClients == 0) {
      portalHadClient = true;
      portalLastActivity = now;
    }
    if (clients == 0) portalDisconnectedAt = now;
    portalClients = clients;
    Serial.printf("[PORTAL] Connected Wi-Fi clients: %u\n", clients);
  }
  if (!portalHadClient && now - portalStarted >= PORTAL_NO_CLIENT_MS) {
    stopPortal("no Wi-Fi client connected");
    return;
  }
  if (portalHadClient && clients == 0 && now - portalDisconnectedAt >= PORTAL_DISCONNECT_MS) {
    stopPortal("all Wi-Fi clients disconnected");
    return;
  }
  if (clients > 0 && now - portalLastActivity >= PORTAL_IDLE_MS) {
    stopPortal("configuration inactivity");
    return;
  }
  dns.processNextRequest();
  server.handleClient();
}

void runPortal() {
  if (!startPortal(false)) return;
  while (portalActive) {
    servicePortal();
    readGPS();
    pollPower();
    delay(10);
  }
}

// =============================================
// MICROSD INITIALIZATION
// =============================================

void saveQueueOffset(uint32_t offset) {
  preferences.begin(STORAGE_NAMESPACE, false);
  preferences.putUInt("queueOffset", offset);
  preferences.end();
  queueOffset = offset;
}

// Mark all currently pending records as delayed.
// Store the end-of-file boundary in ESP32 NVS.
void markPendingAsRecovered() {
  if (!sdReady || !SD.exists(QUEUE_FILE)) return;

  File file = SD.open(QUEUE_FILE, FILE_READ);
  if (!file) return;

  uint32_t end = (uint32_t)file.size();
  file.close();

  if (end <= recoveryUntilOffset ||
      end <= queueOffset) return;

  preferences.begin(STORAGE_NAMESPACE, false);
  preferences.putUInt("recoveryEnd", end);
  preferences.end();

  recoveryUntilOffset = end;

  Serial.printf(
    "[SD] Delayed records marked through byte %lu\n",
    (unsigned long)end
  );
}

// Add the recovery flag to outgoing JSON.
// The original queued JSON remains unchanged.
String withRecoveryFlag(
  const String& payload,
  bool recovered
) {
  String json = payload;
  json.trim();

  if (!json.startsWith("{") ||
      !json.endsWith("}")) {
    return "";
  }

  json.remove(json.length() - 1);

  json += recovered
    ? ",\"recovered_from_storage\":true}"
    : ",\"recovered_from_storage\":false}";

  return json;
}

bool initializeSD() {
  diagLog("[SD] Starting SPI initialization (4 MHz)");
  SPI.begin(SD_SCK, SD_MISO, SD_MOSI, SD_CS);

  pinMode(SD_CS, OUTPUT);
  digitalWrite(SD_CS, HIGH);

  if (!SD.begin(SD_CS, SPI, 4000000)) {
    Serial.println("[SD] Initialization failed");
    diagLog("[SD] Initialization FAILED");
    sdReady = false;
    return false;
  }

  sdReady = true;

  preferences.begin(STORAGE_NAMESPACE, true);
  queueOffset = preferences.getUInt("queueOffset", 0);
  recoveryUntilOffset =
    preferences.getUInt("recoveryEnd", 0);
  preferences.end();

  if (!SD.exists(QUEUE_FILE)) {
    saveQueueOffset(0);

    preferences.begin(STORAGE_NAMESPACE, false);
    preferences.putUInt("recoveryEnd", 0);
    preferences.end();

    recoveryUntilOffset = 0;
  } else {
    File queue = SD.open(QUEUE_FILE, FILE_READ);

    if (queue) {
      uint32_t size = (uint32_t)queue.size();
      queue.close();

      if (queueOffset > size) {
        Serial.println(
          "[SD] Queue offset exceeds file; resetting"
        );
        saveQueueOffset(0);
      }

      if (recoveryUntilOffset > size) {
        Serial.println(
          "[SD] Recovery boundary exceeds file; resetting"
        );

        preferences.begin(STORAGE_NAMESPACE, false);
        preferences.putUInt("recoveryEnd", 0);
        preferences.end();

        recoveryUntilOffset = 0;
      }
    }
  }

  Serial.println("[SD] Card ready");
  diagLog("[SD] Card READY, " + String((unsigned long)(SD.cardSize() / 1048576ULL)) + " MB");
  return true;
}

// =============================================
// STORE GPS ON MICROSD
// =============================================

bool queueGPS(const String& payload) {
  if (!sdReady || payload.isEmpty()) {
    return false;
  }

  File file = SD.open(QUEUE_FILE, FILE_APPEND);

  if (!file) {
    Serial.println("[SD] Queue open failed");
    return false;
  }

  size_t written = file.println(payload);
  file.flush();
  file.close();

  if (written < payload.length()) {
    Serial.println("[SD] Queue write failed");
    return false;
  }

  Serial.println("[SD] GPS fix saved");
  return true;
}

// =============================================
// PPP NETWORK EVENTS
// =============================================

void onEvent(
  arduino_event_id_t event,
  arduino_event_info_t info
) {
  switch (event) {
    case ARDUINO_EVENT_PPP_START:
      Serial.println("[PPP] Started");
      break;

    case ARDUINO_EVENT_PPP_CONNECTED:
      Serial.println("[PPP] Connected");
      break;

    case ARDUINO_EVENT_PPP_GOT_IP:
      Serial.println("[PPP] Got IP");
      break;

    case ARDUINO_EVENT_PPP_LOST_IP:
      Serial.println("[PPP] Lost IP");
      break;

    case ARDUINO_EVENT_PPP_DISCONNECTED:
      Serial.println("[PPP] Disconnected");
      break;

    case ARDUINO_EVENT_PPP_STOP:
      Serial.println("[PPP] Stopped");
      break;

    default:
      break;
  }
}

// =============================================
// CLOCK SYNCHRONIZATION
// =============================================

bool syncClock() {
  configTime(
    0, 0,
    "pool.ntp.org",
    "time.google.com"
  );

  uint32_t started = millis();

  while (millis() - started < 30000) {
    if (time(nullptr) >= 1704067200) {
      Serial.println("[TIME] Synchronized");
      return true;
    }

    readGPS();
    pollPower();
    servicePortal();
    delay(100);
  }

  Serial.println("[TIME] Synchronization failed");
  return false;
}

// =============================================
// PEN HARDWARE RESET (tested GPIO25 transistor wiring)
// =============================================
void monitoredDelay(uint32_t duration) {
  uint32_t started = millis();
  while (millis() - started < duration) {
    readGPS();
    pollPower();
    servicePortal();
    delay(10);
  }
}

void resetModemAtBoot() {
  digitalWrite(PEN_PIN, HIGH);
  pinMode(PEN_PIN, OUTPUT);
  Serial.println("[PEN] Modem OFF (GPIO25 HIGH)");
  diagLog("[PEN] Modem OFF");
  monitoredDelay(MODEM_OFF_MS);
  digitalWrite(PEN_PIN, LOW);
  Serial.println("[PEN] Modem enabled (GPIO25 LOW)");
  diagLog("[PEN] Modem enabled");
  monitoredDelay(MODEM_BOOT_MS);
}

// Call only from main loop, never from a network event callback.
// The modem is power-cycled on the next ESP32 boot, so it is NOT
// toggled here as well. All SD File objects are already closed.
void requestHardwareRecovery(const char* reason) {
  Serial.printf("[RECOVERY] %s; restarting ESP32 for PEN cycle\n", reason);
  markPendingAsRecovered();
  if (recoveryBoots < 10) recoveryBoots++;
  Serial.flush();
  delay(200);
  ESP.restart();
}

// Returns registration state: 1=home, 5=roaming,
// 0/2/3/4=not registered; -1=unreadable.
int queryLTERegistration() {
  if (!pppInitialized || !cmuxReady) return -1;
  String response = PPP.cmd("AT+CEREG?", 3000);
  int start = response.indexOf("+CEREG:");
  if (start < 0) return -1;
  int comma = response.indexOf(',', start);
  if (comma < 0) return -1;
  int end = response.indexOf('\n', comma);
  if (end < 0) end = response.length();
  String status = response.substring(comma + 1, end);
  status.trim();
  int extra = status.indexOf(',');
  if (extra >= 0) status = status.substring(0, extra);
  if (!status.length() || !isDigit(status[0])) return -1;
  int value = status.toInt();
  return (value >= 0 && value <= 5) ? value : -1;
}

// =============================================
// A7670C PPP INITIALIZATION
// =============================================

bool initializeCellular() {
  Serial.println("[MODEM] Starting A7670C");
  diagLog("[MODEM] Starting A7670C");

  PPP.setApn(MODEM_APN);
  PPP.setPin(NULL);

  PPP.setPins(
    MODEM_TX,
    MODEM_RX,
    -1,
    -1,
    ESP_MODEM_FLOW_CONTROL_NONE
  );

  if (!PPP.begin(PPP_MODEM_SIM7600)) {
    Serial.println("[PPP] Begin failed");
  diagLog("[PPP] PPP.begin FAILED");
    return false;
  }

  pppInitialized = true;
  Serial.print("[MODEM] ");
  Serial.println(PPP.moduleName());

  bool attached = PPP.attached();
  uint32_t started = millis();

  while (!attached &&
         millis() - started < 60000) {
    readGPS();
    pollPower();
    servicePortal();
    delay(100);
    attached = PPP.attached();
  }

  if (!attached) {
    Serial.println("[LTE] Attachment failed");
  diagLog("[LTE] LTE attachment FAILED");
    return false;
  }

  Serial.println("[LTE] Attached");

  if (!PPP.mode(ESP_MODEM_MODE_CMUX)) {
    Serial.println("[PPP] CMUX failed");
  diagLog("[SYSTEM] CMUX FAILED");
    return false;
  }
  cmuxReady = true;

  uint32_t ipWaitStarted = millis();
  while (!PPP.connected() && millis() - ipWaitStarted < 30000) {
    readGPS();
    pollPower();
    servicePortal();
    delay(20);
  }
  if (!PPP.connected()) {
    Serial.println("[PPP] IP failed");
  diagLog("[PPP] PPP IP FAILED");
    return false;
  }

  Serial.println("[PPP] Internet connected");
  diagLog("[PPP] PPP Internet connected");
  recoveryBoots = 0;

  if (!syncClock()) {
    return false;
  }

  cellularReady = true;
  clockReady = true;

  Serial.println("[SYSTEM] Cellular ready");
  diagLog("[SYSTEM] Cellular READY");
  return true;
}

// =============================================
// INTERNET STATUS
// =============================================

bool internetAvailable() {
  return cellularReady &&
         clockReady &&
         PPP.connected();
}

// =============================================
// HTTPS FAILURE DIAGNOSTICS
// -2 in THIS firmware means TLS/TCP connect failed,
// not an HTTPClient send-header error.
// =============================================

void logHTTPFailure(int code, const char* path) {
  Serial.printf("[HTTP-DIAG] path=%s result=%d\n", path, code);
  switch (code) {
    case -1: Serial.println("[HTTP-DIAG] Internet/clock not ready; request skipped"); break;
    case -2: Serial.println("[HTTP-DIAG] HTTPS connection to server:443 FAILED"); break;
    case -3: Serial.println("[HTTP-DIAG] Timed out waiting for HTTP response"); break;
    case -4: Serial.println("[HTTP-DIAG] Invalid HTTP status line"); break;
    case -5: Serial.println("[HTTP-DIAG] Device key missing; request skipped"); break;
    default: Serial.println("[HTTP-DIAG] Server returned non-success status or other error"); break;
  }
  Serial.printf("[HTTP-DIAG] PPP initialized=%s CMUX=%s attached=%s connected=%s\n",
    pppInitialized ? "YES" : "NO",
    cmuxReady ? "YES" : "NO",
    pppInitialized && PPP.attached() ? "YES" : "NO",
    pppInitialized && PPP.connected() ? "YES" : "NO");
  Serial.printf("[HTTP-DIAG] cellularReady=%s clockReady=%s SD=%s\n",
    cellularReady ? "YES" : "NO",
    clockReady ? "YES" : "NO",
    sdReady ? "YES" : "NO");
  if (!portalActive && pppInitialized && cmuxReady) {
    String reg = PPP.cmd("AT+CEREG?", 3000);
    String signal = PPP.cmd("AT+CSQ", 3000);
    String attach = PPP.cmd("AT+CGATT?", 3000);
    reg.trim(); signal.trim(); attach.trim();
    Serial.printf("[HTTP-DIAG] LTE: %s\n", reg.length() ? reg.c_str() : "unavailable");
    Serial.printf("[HTTP-DIAG] Signal: %s\n", signal.length() ? signal.c_str() : "unavailable");
    Serial.printf("[HTTP-DIAG] Packet: %s\n", attach.length() ? attach.c_str() : "unavailable");
  } else {
    Serial.println("[HTTP-DIAG] CMUX AT diagnostics unavailable or deferred during portal");
  }
}

// =============================================
// HTTPS POST
// =============================================

int postJSON(
  const char* path,
  const String& payload,
  String* body = nullptr,
  bool pairing = false
) {
  if (!internetAvailable()) return -1;
  if (!pairing && deviceKey.isEmpty()) return -5;
  if (pairing && strcmp(path, PAIR_PATH) != 0) return -5;

  NetworkClientSecure client;

  client.setCACert(ROOT_CA);
  client.setTimeout(15000);

  if (!client.connect(SERVER_HOST, 443)) {
    client.stop();
    logHTTPFailure(-2, path);
    return -2;
  }

  client.print(
    String("POST ") + path +
    (body ? " HTTP/1.0\r\n" : " HTTP/1.1\r\n") +
    "Host: " + SERVER_HOST + "\r\n" +
    "Content-Type: application/json\r\n" +
    "X-Device-ID: " + deviceID + "\r\n" +
    (pairing ? String("X-Pairing-Secret: ") + PAIRING_SECRET : String("X-Device-Key: ") + deviceKey) + "\r\n" +
    "Content-Length: " +
    String(payload.length()) +
    "\r\nConnection: close\r\n\r\n" +
    payload
  );

  uint32_t started = millis();

  while (!client.available() &&
         millis() - started < 15000) {
    readGPS();
    pollPower();
    servicePortal();
    delay(10);
  }

  if (!client.available()) {
    client.stop();
    logHTTPFailure(-3, path);
    return -3;
  }

  String response = client.readStringUntil('\n');
  response.trim();

  int firstSpace = response.indexOf(' ');
  if (firstSpace < 0) {
    client.stop();
    Serial.printf("[HTTP-DIAG] Malformed response status: %s\n", response.c_str());
    logHTTPFailure(-4, path);
    return -4;
  }

  int code = response.substring(firstSpace + 1).toInt();
  if (body && ((code >= 200 && code < 300) || code == 401)) {
    // Require Content-Length; reject chunked/oversized/incomplete replies.
    int length = -1;
    bool chunked = false, headersDone = false;
    String line;
    uint32_t deadlineStart = millis();
    unsigned headerBytes = 0;
    while (millis() - deadlineStart < 3000 && headerBytes < 8192) {
      if (!client.available()) {
        if (!client.connected()) break;
        readGPS(); pollPower(); servicePortal(); delay(1); continue;
      }
      char c = client.read(); ++headerBytes;
      if (c == '\n') {
        line.trim();
        if (line.isEmpty()) { headersDone = true; break; }
        line.toLowerCase();
        if (line.startsWith("content-length:")) length = line.substring(15).toInt();
        if (line.startsWith("transfer-encoding:")) chunked = true;
        line = "";
      } else if (line.length() < 1024) line += c;
      else break;
    }
    if (headersDone && !chunked && length > 0 && length <= 2048) {
      while (body->length() < (unsigned)length && millis() - deadlineStart < 3000) {
        if (client.available()) *body += (char)client.read();
        else {
          if (!client.connected()) break;
          readGPS(); pollPower(); servicePortal(); delay(1);
        }
      }
      if (body->length() != (unsigned)length) *body = "";
    }
  }
  client.stop();
  if ((code < 200 || code >= 300) && code != 401) logHTTPFailure(code, path);
  return code;
}

// Pairing contract: authenticated poll via a unique factory secret; server
// returns a key ONLY after an authorized manager explicitly approves pairing.
// A pending response is HTTP 202 (or 200 with status pending). Never rotate
// a working key. Keep the old key until the replacement is durably saved.
void pollPairing() {
  if (portalActive || (!deviceKey.isEmpty() && !keyRejected) || !internetAvailable()) return;
  uint32_t now = millis();
  if (now - lastPair < PAIR_INTERVAL_MS) return;
  lastPair = now;
  String body;
  int code = postJSON(PAIR_PATH, "{}", &body, true);
  Serial.printf("[PAIRING] HTTP %d\n", code);
  if (code != 200 || body.isEmpty()) return;
  JsonDocument doc;
  if (deserializeJson(doc, body)) return;
  if (!doc["success"].is<bool>() || !doc["success"].as<bool>()) return;
  if (strcmp(doc["status"] | "", "approved") != 0 || deviceID != (doc["device_id"] | "")) return;
  String key = doc["device_key"] | "";
  // Django's token_urlsafe(32) format; forbid header injection.
  if (key.length() != 43) return;
  for (unsigned i = 0; i < key.length(); ++i) {
    char c = key[i];
    if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
          (c >= '0' && c <= '9') || c == '-' || c == '_')) return;
  }
  if (!preferences.begin(STORAGE_NAMESPACE, false)) return;
  size_t written = preferences.putString("deviceKey", key);
  preferences.end();
  if (written != key.length()) { Serial.println("[PAIRING] Key storage failed; retrying"); return; }
  deviceKey = key;
  keyRejected = false;
  invalidKeyCount = 0;
  recoveryAttempted = false;
  // No restart needed. Normal authenticated heartbeat confirms installation.
  lastStatus = millis() - STATUS_INTERVAL_MS;
  Serial.println("[PAIRING] Credentials saved; normal authentication will confirm pairing");
}

// Send at most one buffered startup event per attempt, and only when
// the existing cellular connection is ready. No HTTP calls during boot.
void uploadStartupLogs() {
  if (startupLogNext >= startupLogCount) return;
  if (!internetAvailable() || deviceKey.isEmpty()) return;
  if (millis() - lastLogUploadAttempt < LOG_RETRY_MS) return;
  lastLogUploadAttempt = millis();

  const StartupEvent& item = startupEvents[startupLogNext];
  String payload = String("{\"level\":\"") + item.level +
    "\",\"event\":\"" + item.event +
    "\",\"message\":\"" + jsonEscapeLog(item.message) +
    "\",\"uptime_ms\":" + String(item.uptime) + "}";
  int code = postJSON(LOG_PATH, payload);
  Serial.printf("[DIAG] Upload %u/%u HTTP %d (%s)\n",
                startupLogNext + 1, startupLogCount, code, item.event);
  if (code >= 200 && code < 300) startupLogNext++;
}

// =============================================
// HEARTBEAT
// =============================================

void sendHeartbeat() {
  String json = String("{\"status\":\"") +
    (hasValidGPS() ? "gps_fixed" : "waiting_for_gps_fix") +
    "\",\"satellites\":" + String(satelliteCount()) +
    ",\"last_portal_command_id\":" + String(lastPortalCommand) +
    ",\"opened_portal_command_id\":" + String(openedPortalCommand) +
    ",\"portal_active\":" + (portalActive ? "true" : "false") + "}";
  String body;
  int code = postJSON(STATUS_PATH, json, &body);
  Serial.printf("[HEARTBEAT] HTTP %d\n", code);
  if (code == 401) {
    JsonDocument errorDoc;
    if (!deserializeJson(errorDoc, body) &&
        errorDoc["error_code"].is<const char*>() &&
        strcmp(errorDoc["error_code"].as<const char*>(), "INVALID_DEVICE_KEY") == 0) {
      if (!keyRejected) { unpairedSince = millis(); lastPair = millis() - PAIR_INTERVAL_MS; }
      keyRejected = true;
      if (invalidKeyCount < 3) ++invalidKeyCount;
      Serial.printf("[RECOVERY] Confirmed invalid key: %u/3\n", invalidKeyCount);
      if (invalidKeyCount >= 3 && !portalActive &&
          millis() - unpairedSince >= MANUAL_FALLBACK_MS &&
          (!recoveryAttempted || millis() - recoveryClosedAt >= RECOVERY_COOLDOWN_MS)) {
        recoveryAttempted = true;
        recoveryClosedAt = millis();
        if (!startPortal(false, true)) Serial.println("[RECOVERY] AP startup failed");
      }
    } else invalidKeyCount = 0;
    return;
  }
  invalidKeyCount = 0;
  if (code >= 200 && code < 300) {
    keyRejected = false;
    recoveryAttempted = false;
  }
  if (code < 200 || code >= 300 || body.isEmpty() || portalActive) return;
  JsonDocument doc;
  if (deserializeJson(doc, body)) return;
  const char* action = doc["command"] | "";
  const char* target = doc["target_device_id"] | "";
  uint32_t id = doc["command_id"] | 0U;
  int64_t expiry = doc["expires_at"] | (int64_t)0;
  int64_t now = (int64_t)time(nullptr);
  String password = doc["portal_password"] | "";
  uint32_t duration = doc["duration"] | 60U;
  if (duration < 60 || duration > PORTAL_MAX_SECONDS) return;
  if (strcmp(action, "OPEN_PORTAL") || deviceID != target ||
      id <= lastPortalCommand || now < 1704067200LL || expiry <= now ||
      expiry > now + 60 || password.length() < 12 || password.length() > 63) return;
  if (!preferences.begin(STORAGE_NAMESPACE, false)) return;
  size_t saved = preferences.putUInt("portalCmd", id);
  preferences.end();
  if (saved != sizeof(uint32_t)) return;
  lastPortalCommand = id;
  remotePassword = password;
  portalDurationMs = duration * 1000UL;
  if (startPortal(true)) {
    openedPortalCommand = id;
    // Schedule prompt acknowledgement, rather than waiting another 30 s.
    lastStatus = millis() - STATUS_INTERVAL_MS;
    Serial.printf("[PORTAL] Opened command %lu\n", (unsigned long)id);
  } else {
    remotePassword = "";
    Serial.println("[PORTAL] AP startup failed");
  }
}

// =============================================
// GPS SAMPLING
// =============================================

void sampleGPS() {
  readGPS();

  String payload = buildGPSPayload();
  if (payload.isEmpty()) return;

  // Queue first, even when online.
  if (sdReady) {
    if (queueGPS(payload)) {
      if (!internetAvailable() || keyRejected || deviceKey.isEmpty()) {
        markPendingAsRecovered();
      }
      return;
    }
  }

  // Direct upload if SD unavailable.
  if (internetAvailable() && !keyRejected && !deviceKey.isEmpty()) {
    int code = postJSON(
      GPS_PATH,
      withRecoveryFlag(payload, false)
    );

    Serial.printf(
      "[GPS] Direct HTTP %d\n",
      code
    );
  } else {
    Serial.println(
      "[GPS] Fix lost: SD and internet unavailable"
    );
  }
}

// =============================================
// REPLAY SAVED GPS RECORDS
// =============================================

void uploadOfflineGPS() {
  if (!sdReady || !internetAvailable()) {
    return;
  }

  if (!SD.exists(QUEUE_FILE)) {
    return;
  }

  File file = SD.open(QUEUE_FILE, FILE_READ);
  if (!file) return;

  uint32_t fileSize = file.size();

  if (queueOffset > fileSize) {
    Serial.println("[SD] Invalid queue offset");
    file.close();
    return;
  }

  if (!file.seek(queueOffset)) {
    file.close();
    return;
  }

  int uploaded = 0;

  while (uploaded < REPLAY_BATCH_SIZE &&
         file.available() &&
         internetAvailable()) {

    // Yield between HTTP requests; never interrupt an in-flight request.
    if (powerUploadDue()) break;
    String payload = file.readStringUntil('\n');
    uint32_t nextOffset = file.position();

    // Protect incomplete final records.
    if (!payload.endsWith("\r") &&
        nextOffset == fileSize) {

      if (fileSize > 0) {
        file.seek(fileSize - 1);
        int lastByte = file.read();

        if (lastByte != '\n') {
          Serial.println("[SD] Partial final record");
          break;
        }
      }
    }

    payload.trim();

    if (payload.isEmpty()) {
      saveQueueOffset(nextOffset);
      file.seek(nextOffset);
      continue;
    }

    // Mark only records behind the recovery boundary.
    bool recovered =
      nextOffset <= recoveryUntilOffset;

    String outbound =
      withRecoveryFlag(payload, recovered);

    if (outbound.isEmpty()) {
      Serial.println(
        "[SD] Invalid queued JSON; preserving record"
      );
      break;
    }

    int code = postJSON(GPS_PATH, outbound);

    Serial.printf(
      "[SD] Replay HTTP %d (%s)\n",
      code,
      recovered ? "recovered" : "normal"
    );

    if (code >= 200 && code < 300) {
      saveQueueOffset(nextOffset);
      uploaded++;
      file.seek(nextOffset);
    } else {
      // Failed upload: preserve queue and mark backlog.
      file.close();
      markPendingAsRecovered();
      return;
    }
  }

  bool complete = queueOffset >= fileSize;
  file.close();

  if (complete) {
    if (SD.remove(QUEUE_FILE)) {
      saveQueueOffset(0);

      preferences.begin(STORAGE_NAMESPACE, false);
      preferences.putUInt("recoveryEnd", 0);
      preferences.end();

      recoveryUntilOffset = 0;

      Serial.println("[SD] Queue cleared");
    }
  }
}

// =============================================
// CONNECTION RECOVERY
// =============================================

void checkCellularRecovery() {
  uint32_t now = millis();
  bool connected = pppInitialized && PPP.connected();

  // A valid PPP connection needs no reset. Clock sync can fail
  // independently, so don't classify that as a PPP failure.
  if (connected) {
    offlineSince = 0;
    registeredNoPPPSince = 0;
    unknownSince = 0;
    consecutiveATFailures = 0;
    recoveryBoots = 0;
    cellularReady = true;
    if (!clockReady && now - lastClockRetry >= 60000) {
      lastClockRetry = now;
      clockReady = syncClock();
    }
    return;
  }

  if (!offlineSince) {
    offlineSince = now ? now : 1;
    Serial.println("[RECOVERY] PPP offline; GPS/SD logging continues");
  }
  markPendingAsRecovered();

  // When CMUX never initialized, AT queries may be unavailable.
  // Keep GPS logging for a long cooldown before a clean boot retry.
  if (!cmuxReady) {
    if (!unknownSince) unknownSince = now ? now : 1;
    uint32_t retry = UNKNOWN_RETRY_MS;
    if (recoveryBoots >= 3) retry = 900000; // 15 min after repeated failures
    if (now - unknownSince >= retry) {
      requestHardwareRecovery("PPP initialization/CMUX unavailable");
    }
    return;
  }

  if (now - lastLTECheck < LTE_CHECK_MS) return;
  lastLTECheck = now;
  lteRegistration = queryLTERegistration();
  Serial.printf("[LTE] CEREG=%d PPP=%s\n", lteRegistration,
                connected ? "CONNECTED" : "DISCONNECTED");

  if (lteRegistration == 1 || lteRegistration == 5) {
    consecutiveATFailures = 0;
    unknownSince = 0;
    if (!registeredNoPPPSince) {
      registeredNoPPPSince = now ? now : 1;
      Serial.println("[RECOVERY] LTE registered; waiting for PPP recovery");
    } else if (now - registeredNoPPPSince >= PPP_GRACE_MS) {
      requestHardwareRecovery("LTE registered but PPP still disconnected");
    }
  } else if (lteRegistration >= 0) {
    // No LTE coverage / registration denied: do NOT reboot.
    registeredNoPPPSince = 0;
    unknownSince = 0;
    consecutiveATFailures = 0;
    Serial.println("[RECOVERY] No LTE registration; staying in offline GPS mode");
  } else {
    registeredNoPPPSince = 0;
    if (consecutiveATFailures < 255) consecutiveATFailures++;
    if (!unknownSince) unknownSince = now ? now : 1;
    Serial.println("[RECOVERY] LTE status unreadable; deferring reset");
    if (consecutiveATFailures >= 5 &&
        now - unknownSince >= 60000) {
      requestHardwareRecovery("AT registration checks repeatedly failed");
    }
  }
}

// =============================================
// SETUP
// =============================================

// UPS monitoring: ADC inputs are fed by external 10k/10k dividers.
const char* POWER_FILE = "/usb_events_v1.txt";
uint8_t powerStable = 255, powerCandidate = 255;
uint32_t powerCandidateSince = 0, lastPowerPoll = 0, lastPowerUpload = 0;
bool powerRetryPending = false;
bool powerSDPending = false;
const uint32_t POWER_RETRY_MS = 5000;
bool powerMonitorReady = false;
uint32_t powerOffset = 0;
const uint8_t POWER_RAM_CAP = 16;
String powerRAM[POWER_RAM_CAP];
uint8_t powerRAMCount = 0;

void savePowerEvent(const String& payload) {
  if (sdReady) {
    File f = SD.open(POWER_FILE, FILE_APPEND);
    if (f) {
      size_t n = f.println(payload);
      f.flush(); f.close();
      if (n >= payload.length() + 1) { powerSDPending = true; return; }
    }
    Serial.println("[POWER] SD write failed; using RAM");
  }
  if (powerRAMCount < POWER_RAM_CAP) powerRAM[powerRAMCount++] = payload;
  else Serial.println("[POWER] RAM queue full; event lost");
}

void pollPower() {
  if (!powerMonitorReady) return;
  uint32_t now = millis();
  if (now - lastPowerPoll < 20) return;
  lastPowerPoll = now;
  uint32_t car = analogReadMilliVolts(CAR_SENSE);
  uint32_t bat = analogReadMilliVolts(BATTERY_SENSE);
  // Hysteresis around nominal 1500 mV threshold.
  uint8_t previous = powerCandidate == 255 ? 0 : powerCandidate;
  uint8_t state = (car >= ((previous & 1) ? 1300 : 1700) ? 1 : 0) |
                  (bat >= ((previous & 2) ? 1300 : 1700) ? 2 : 0);
  if (state != powerCandidate) {
    powerCandidate = state; powerCandidateSince = now; return;
  }
  if (state == powerStable || now - powerCandidateSince < 200) return;
  uint8_t previousStable = powerStable;
  bool initial = previousStable == 255;
  powerStable = state;
  for (uint8_t bit = 1; bit <= 2; bit <<= 1) {
    if (!initial && !((previousStable ^ state) & bit)) continue;
    bool on = (state & bit) != 0;
    const char* event = bit == 1 ? (on ? "USB_POWER_ON" : "USB_POWER_OFF") :
      (on ? "BATTERY_POWER_ON" : "BATTERY_POWER_OFF");
    String message = String(bit == 1 ? "Car power " : "Backup power ") +
      (on ? "connected" : "disconnected") + (initial ? " (initial state)" : "") +
      "; sense=" + String(bit == 1 ? car : bat) + "mV";
    Serial.println(String("[POWER] ") + event + " | " + message);
    String payload = String("{\"level\":\"INFO\",\"event\":\"") + event +
      "\",\"message\":\"" + jsonEscapeLog(message.c_str()) +
      "\",\"uptime_ms\":" + String(now) + "}";
    savePowerEvent(payload);
  }
}

void initializePowerMonitor() {
  pinMode(CAR_SENSE, INPUT); pinMode(BATTERY_SENSE, INPUT);
  analogSetPinAttenuation(CAR_SENSE, ADC_11db);
  analogSetPinAttenuation(BATTERY_SENSE, ADC_11db);
  preferences.begin(STORAGE_NAMESPACE, true);
  powerOffset = preferences.getUInt("usbEvtOffset", 0);
  preferences.end();
  if (sdReady && SD.exists(POWER_FILE)) {
    File f = SD.open(POWER_FILE, FILE_READ);
    if (f) {
      powerSDPending = f.size() > 0 && powerOffset != f.size();
      f.close();
    }
  }
  powerMonitorReady = true;
  pollPower();
}

bool powerUploadDue() {
  if (!internetAvailable() || deviceKey.isEmpty() || keyRejected) return false;
  if (powerRetryPending && millis() - lastPowerUpload < POWER_RETRY_MS) return false;
  return powerRAMCount || powerSDPending;
}

void uploadPowerEvents() {
  if (!powerUploadDue()) return;
  // Retry failures at a bounded rate; successful sends need no 5 s delay.
  lastPowerUpload = millis();
  powerRetryPending = true;
  if (sdReady && powerSDPending && SD.exists(POWER_FILE)) {
    File f = SD.open(POWER_FILE, FILE_READ);
    if (f) {
      if (powerOffset > f.size()) powerOffset = 0;
      if (powerOffset < f.size() && f.seek(powerOffset)) {
        String payload = f.readStringUntil('\n');
        uint32_t next = f.position();
        f.close(); payload.trim();
        if (payload.startsWith("{") && payload.endsWith("}")) {
          int code = postJSON(LOG_PATH, payload);
          Serial.printf("[POWER] Upload HTTP %d\n", code);
          if (code < 200 || code >= 300) { lastPowerUpload = millis(); return; }
        } else Serial.println("[POWER] Skipping malformed SD event");
        if (!preferences.begin(STORAGE_NAMESPACE, false)) return;
        size_t saved = preferences.putUInt("usbEvtOffset", next);
        preferences.end();
        if (saved != sizeof(uint32_t)) return;
        powerOffset = next;
        // New events may have been appended while the HTTP request ran.
        File remaining = SD.open(POWER_FILE, FILE_READ);
        if (remaining) {
          powerSDPending = powerOffset != remaining.size();
          remaining.close();
        }
        powerRetryPending = false;
        return;
      }
      if (powerOffset == f.size()) powerSDPending = false;
      f.close();
    }
  }
  if (powerRAMCount) {
    int code = postJSON(LOG_PATH, powerRAM[0]);
    Serial.printf("[POWER] RAM upload HTTP %d\n", code);
    if (code >= 200 && code < 300) {
      for (uint8_t i = 1; i < powerRAMCount; i++) powerRAM[i-1] = powerRAM[i];
      powerRAM[--powerRAMCount] = "";
      powerRetryPending = false;
    } else lastPowerUpload = millis();
  }
}

void setup() {
  digitalWrite(PEN_PIN, LOW);
  pinMode(PEN_PIN, OUTPUT);
  Serial.begin(115200);
  Serial.printf("RESET REASON: %d\n", esp_reset_reason());
  delay(2000);

  Serial.println();
  Serial.println("==============================");
  Serial.println(" GPS TRACKER");
  Serial.println(" MICROSD OFFLINE LOGGING");
  Serial.println("==============================");
  recordStartupEvent("INFO", "BOOT", "ESP32 startup; reset reason " + String((int)esp_reset_reason()));

  GPSserial.begin(
    GPS_BAUD,
    SERIAL_8N1,
    GPS_RX,
    -1
  );

  initializeSD();
  initializePowerMonitor();
  // Capture power transitions during the modem power cycle as well.
  resetModemAtBoot();

  deviceID = generateDeviceID();
  loadDeviceKey();
  preferences.begin(STORAGE_NAMESPACE, true);
  lastPortalCommand = preferences.getUInt("portalCmd", 0);
  preferences.end();

  Serial.println("[DEVICE] " + deviceID);

  if (deviceKey.isEmpty()) {
    Serial.println("[PAIRING] Waiting for manager approval over cellular");
  } else {
    Serial.println("[PORTAL] Saved key found; skipping setup portal");
  }

  Network.onEvent(onEvent);

  bool connected = initializeCellular();
  lastLTECheck = millis() - LTE_CHECK_MS;

  unpairedSince = millis();
  lastPair = millis() - PAIR_INTERVAL_MS;
  lastStatus = millis();
  if (connected && !deviceKey.isEmpty()) {
    uploadPowerEvents();
    sendHeartbeat();
  }

  lastGPS = millis();
  lastReplay = millis();

  Serial.println("[SYSTEM] Main loop started");
  diagLog("[SYSTEM] Main loop started");
  // Startup events will be uploaded by the main loop once online.
}

// =============================================
// MAIN LOOP
// =============================================

void loop() {
  servicePortal();
  readGPS();
  pollPower();
  if (portalCloseRequested) { delay(10); return; }

  // Defer blocking AT recovery and resets while a local user is configuring.
  if (!portalActive) checkCellularRecovery();
  // First network slot goes to car/backup power events.
  uploadPowerEvents();

  // Keep heartbeat deadlines even with a power backlog; remote portal
  // commands and acknowledgements must not be starved.
  uint32_t now = millis();
  if (!deviceKey.isEmpty() && !recoveryPortal && internetAvailable() && now - lastStatus >= (keyRejected ? RECOVERY_RETRY_MS : STATUS_INTERVAL_MS)) {
    lastStatus = now;
    sendHeartbeat();
  }

  // Continue GPS sampling online and offline.
  now = millis();
  if (now - lastGPS >= GPS_INTERVAL_MS) {
    lastGPS = now;
    sampleGPS();
  }

  // Pair only when unconfigured or explicitly rejected; never send the pairing
  // secret to regular telemetry endpoints. Manual fallback stays available.
  if (!portalActive && (deviceKey.isEmpty() || keyRejected)) {
    pollPairing();
    if (deviceKey.isEmpty() && !fallbackAttempted &&
        millis() - unpairedSince >= MANUAL_FALLBACK_MS) {
      fallbackAttempted = true;
      startPortal(false);
    }
  }
  if (!internetAvailable()) { delay(10); return; }

  // During setup keep power events and heartbeats, but defer routine uploads.
  // GPS samples still enter the existing SD queue.
  if (portalActive || keyRejected || deviceKey.isEmpty()) { delay(10); return; }

  // Give newly detected events another chance before routine traffic.
  if (powerUploadDue()) { delay(10); return; }

  now = millis();
  if (now - lastReplay >= REPLAY_INTERVAL_MS) {
    lastReplay = now;
    uploadOfflineGPS();
  }

  // Routine startup diagnostics are lowest priority.
  if (!powerUploadDue()) uploadStartupLogs();
  delay(10);
}
