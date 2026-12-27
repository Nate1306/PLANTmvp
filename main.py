from machine import ADC, Pin, unique_id
import time
import sys
import select
import json
import struct
import bluetooth

# --- חיבורים (L298N ערוץ B) ---
ENB_PIN = 27
IN3_PIN = 26
IN4_PIN = 25
MOISTURE_PIN = 33

rgb_g = Pin(17, Pin.OUT)
rgb_b = Pin(18, Pin.OUT)
rgb_r = Pin(19, Pin.OUT)

enb = Pin(ENB_PIN, Pin.OUT)
in3 = Pin(IN3_PIN, Pin.OUT)
in4 = Pin(IN4_PIN, Pin.OUT)

adc = ADC(Pin(MOISTURE_PIN))
adc.atten(ADC.ATTN_11DB)

# --- הגדרות סף ומחזורי השקיה (האתר ממלא את הקטע הזה) ---
# <CONFIG>
PLANT_NAME = "default"
DRY_THRESHOLD = 2600     # ערך ADC שמעליו האדמה נחשבת יבשה ומתחילה השקיה
WET_THRESHOLD = 1500     # ערך ADC שממנו ומטה האדמה מספיק רטובה לעצירה
ON_MS = 5000             # זמן הפעלה רצוף לפני מנוחה קצרה
REST_MS = 3000           # מנוחה קצרה אם עדיין יבש
# </CONFIG>
LOOP_SLEEP_S = 1

# בטיחות: אחרי כל כך הרבה מחזורי השקיה בלי להגיע ל-WET עוצרים
MAX_BURSTS = 10

CONFIG_FILE = "config.json"
# הגדרות שמורות תקפות רק לאותה גרסה של main.py
BASE = [DRY_THRESHOLD, WET_THRESHOLD, ON_MS, REST_MS]

watering = False
pump_running = False
fault = False
bursts = 0
last_switch_ms = time.ticks_ms()


def set_rgb(r, g, b):
    rgb_r.value(1 if r else 0)
    rgb_g.value(1 if g else 0)
    rgb_b.value(1 if b else 0)


def pump_on():
    in3.value(0)
    in4.value(1)
    enb.value(1)


def pump_off():
    enb.value(0)
    in3.value(0)
    in4.value(0)


def read_adc_median():
    vals = []
    for _ in range(7):
        try:
            vals.append(adc.read())
        except Exception:
            pass
        time.sleep_ms(10)
    if not vals:
        return None
    vals.sort()
    return vals[len(vals) // 2]


# --- קבלת הגדרות מהאתר ---
def apply_config(c):
    global PLANT_NAME, DRY_THRESHOLD, WET_THRESHOLD
    global ON_MS, REST_MS, watering, pump_running, fault, bursts
    dry = int(c["dry"])
    wet = int(c["wet"])
    on = int(c["on_ms"])
    rest = int(c["rest_ms"])
    if not (0 <= wet < dry <= 4095 and 1000 <= on <= 15000 and 1000 <= rest <= 600000):
        raise ValueError("value out of range")
    PLANT_NAME = str(c.get("name", "plant"))[:30]
    DRY_THRESHOLD, WET_THRESHOLD = dry, wet
    ON_MS, REST_MS = on, rest
    pump_off()
    watering = False
    pump_running = False
    fault = False
    bursts = 0


# שם ייחודי לכל לוח, כדי להבדיל בין כמה מכשירים
DEVICE_ID = "PlantBot-%02X%02X" % tuple(unique_id()[-2:])


def blink():
    for _ in range(5):
        set_rgb(1, 1, 1)
        time.sleep_ms(150)
        set_rgb(0, 0, 0)
        time.sleep_ms(150)


def handle_line(line, reply):
    if line == "ID":
        reply("ID:" + DEVICE_ID)
        return
    if line == "BLINK":
        blink()
        return
    if not line.startswith("CFG "):
        return
    try:
        c = json.loads(line[4:])
        apply_config(c)
    except Exception as e:
        print("Bad config:", e)
        reply("ERR")
        return
    try:
        with open(CONFIG_FILE, "w") as f:
            json.dump({"base": BASE, "cfg": c}, f)
    except Exception as e:
        print("Save error:", e)
        reply("ERR SAVE")
        return
    print("New config for", PLANT_NAME)
    reply("OK")


def load_config():
    try:
        with open(CONFIG_FILE) as f:
            saved = json.load(f)
        if saved["base"] == BASE:
            apply_config(saved["cfg"])
    except (OSError, ValueError, KeyError):
        pass


# --- USB ---
usb_poll = select.poll()
usb_poll.register(sys.stdin, select.POLLIN)
usb_buf = ""


def usb_reply(text):
    print(text)


def check_usb():
    global usb_buf
    while usb_poll.poll(0):
        ch = sys.stdin.read(1)
        if ch in ("\n", "\r"):
            if usb_buf:
                handle_line(usb_buf, usb_reply)
            usb_buf = ""
        elif len(usb_buf) < 300:
            usb_buf += ch


# --- Bluetooth (Nordic UART Service) ---
_UART_UUID = bluetooth.UUID("6E400001-B5A3-F393-E0A9-E50E24DCCA9E")
_UART_TX = (bluetooth.UUID("6E400003-B5A3-F393-E0A9-E50E24DCCA9E"), 0x0010)  # notify
_UART_RX = (bluetooth.UUID("6E400002-B5A3-F393-E0A9-E50E24DCCA9E"), 0x0008)  # write
BLE_NAME = DEVICE_ID.encode()

ble = bluetooth.BLE()
ble.active(True)
ble_connections = set()
ble_buf = bytearray()


def advertise():
    payload = b"\x02\x01\x06" + struct.pack("BB", len(BLE_NAME) + 1, 0x09) + BLE_NAME
    ble.gap_advertise(500000, adv_data=payload)


def ble_irq(event, data):
    global ble_buf
    if event == 1:  # connect
        ble_connections.add(data[0])
    elif event == 2:  # disconnect
        ble_connections.discard(data[0])
        ble_buf = bytearray()
        advertise()
    elif event == 3 and data[1] == rx_handle:  # write
        ble_buf += ble.gatts_read(rx_handle)


ble.irq(ble_irq)
((tx_handle, rx_handle),) = ble.gatts_register_services(((_UART_UUID, (_UART_TX, _UART_RX)),))
ble.gatts_set_buffer(rx_handle, 512, True)
advertise()


def ble_reply(text):
    for conn in list(ble_connections):
        try:
            ble.gatts_notify(conn, tx_handle, text + "\n")
        except OSError:
            pass


def check_ble():
    global ble_buf
    while b"\n" in ble_buf:
        end = ble_buf.find(b"\n")
        line = bytes(ble_buf[:end])
        ble_buf = ble_buf[end + 1:]
        try:
            handle_line(line.decode().strip(), ble_reply)
        except UnicodeError:
            ble_reply("ERR")
    if len(ble_buf) > 300:
        ble_buf = bytearray()


def wait(seconds):
    for _ in range(int(seconds * 10)):
        check_usb()
        check_ble()
        time.sleep_ms(100)


# מצב לאתר: I רגיל, P שואב, R מנוחה, F תקלה, S בעיית חיישן
def state_code():
    if fault:
        return "F"
    if not watering:
        return "I"
    return "P" if pump_running else "R"


def step():
    global watering, pump_running, fault, bursts, last_switch_ms
    raw = read_adc_median()
    now = time.ticks_ms()

    if raw is None:
        pump_off()
        pump_running = False
        print("ADC read error")
        return

    # קריאה בקצה הטווח = כנראה חיישן מנותק
    if raw <= 50 or raw >= 4090:
        pump_off()
        watering = False
        pump_running = False
        set_rgb(1, 0, 1)
        ble_reply("V:%d,S" % raw)
        print("ADC:", raw, "| check sensor wiring")
        return

    if fault:
        pump_off()
        set_rgb(1, 0, 1)

    # כניסה למצב השקיה רק כשהאדמה יבשה מספיק
    elif not watering and raw >= DRY_THRESHOLD:
        watering = True
        pump_running = True
        bursts = 1
        last_switch_ms = now
        pump_on()
        set_rgb(1, 0, 0)

    # יציאה מהשקיה רק כשמגיעים לסף הרטיבות
    elif watering and raw <= WET_THRESHOLD:
        watering = False
        pump_running = False
        pump_off()
        set_rgb(0, 1, 0)

    # בתוך מצב השקיה: הפעלה במחזורים עם מנוחה קצרה
    elif watering:
        elapsed = time.ticks_diff(now, last_switch_ms)
        if pump_running and elapsed >= ON_MS:
            pump_running = False
            last_switch_ms = now
            pump_off()
            set_rgb(1, 1, 0)
        elif not pump_running and elapsed >= REST_MS:
            if bursts >= MAX_BURSTS:
                fault = True
                watering = False
                pump_off()
                set_rgb(1, 0, 1)
            else:
                bursts += 1
                pump_running = True
                last_switch_ms = now
                pump_on()
                set_rgb(1, 0, 0)

    # מצב רגיל (לא יבש ולא רטוב מספיק לכיבוי)
    else:
        pump_off()
        set_rgb(0, 1, 0)

    ble_reply("V:%d,%s" % (raw, state_code()))
    print("ADC:", raw, "| watering:", watering, "| pump:", "ON" if pump_running else "OFF",
          "| fault:", fault)


pump_off()
set_rgb(0, 0, 1)
load_config()
print("Sensor irrigation mode started")

try:
    while True:
        try:
            step()
            # בזמן השקיה בודקים כל חצי שנייה, כדי לעצור בזמן
            wait(0.5 if watering else LOOP_SLEEP_S)
        except Exception as e:
            print("Loop error:", e)
            pump_off()
            pump_running = False
            set_rgb(1, 0, 1)
            time.sleep(LOOP_SLEEP_S)
finally:
    pump_off()
