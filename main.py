from machine import ADC, Pin, unique_id
import time
import sys
import select
import json
import struct
import bluetooth

# --- חיבורי חומרה (ערוץ B ב-L298N: ENB=27, IN3=26, IN4=25) ---
rgb_g = Pin(17, Pin.OUT)
rgb_b = Pin(18, Pin.OUT)
rgb_r = Pin(19, Pin.OUT)

moisture_adc = ADC(Pin(33))
moisture_adc.atten(ADC.ATTN_11DB)

pump_enb = Pin(27, Pin.OUT)
in3 = Pin(26, Pin.OUT)
in4 = Pin(25, Pin.OUT)

# --- הגדרות (האתר ממלא את הערכים בקטע הזה) ---
# <CONFIG>
PLANT_NAME = "default"
DRY_THRESHOLD = 2600
WET_THRESHOLD = 1500
PUMP_ON_SECONDS = 6
PUMP_REST_SECONDS = 3
# </CONFIG>
LOOP_SLEEP_SECONDS = 1

# בטיחות: אחרי כל כך הרבה מחזורי השקיה בלי להגיע ל-WET עוצרים
MAX_BURSTS = 10

CONFIG_FILE = "config.json"
# הגדרות שמורות תקפות רק לאותה גרסה של main.py
BASE = [DRY_THRESHOLD, WET_THRESHOLD, PUMP_ON_SECONDS, PUMP_REST_SECONDS]

watering = False
fault = False
bursts = 0
last_toggle = time.ticks_ms()


def set_rgb(r, g, b):
    rgb_r.value(1 if r else 0)
    rgb_g.value(1 if g else 0)
    rgb_b.value(1 if b else 0)


def pump_on():
    in3.value(0)
    in4.value(1)
    pump_enb.value(1)


def pump_off():
    pump_enb.value(0)
    in3.value(0)
    in4.value(0)


def read_moisture():
    samples = []
    for _ in range(7):
        try:
            samples.append(moisture_adc.read())
        except Exception:
            pass
        time.sleep_ms(10)
    if not samples:
        return None
    samples.sort()
    return samples[len(samples) // 2]


# --- קבלת הגדרות מהאתר ---
def apply_config(c):
    global PLANT_NAME, DRY_THRESHOLD, WET_THRESHOLD
    global PUMP_ON_SECONDS, PUMP_REST_SECONDS, watering, fault, bursts
    dry = int(c["dry"])
    wet = int(c["wet"])
    on = int(c["on"])
    rest = int(c["rest"])
    if not (0 <= wet < dry <= 4095 and 1 <= on <= 15 and 1 <= rest <= 600):
        raise ValueError("value out of range")
    PLANT_NAME = str(c.get("name", "plant"))[:30]
    DRY_THRESHOLD, WET_THRESHOLD = dry, wet
    PUMP_ON_SECONDS, PUMP_REST_SECONDS = on, rest
    pump_off()
    watering = False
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


def step():
    global watering, fault, bursts, last_toggle
    val = read_moisture()
    now = time.ticks_ms()

    if val is None:
        pump_off()
        print("ADC read error")
        set_rgb(1, 0, 1)
        return

    ble_reply("V:%d" % val)

    # קריאה בקצה הטווח = כנראה חיישן מנותק
    if val <= 50 or val >= 4090:
        pump_off()
        watering = False
        set_rgb(1, 0, 1)
        print("ADC:", val, "check sensor wiring")
        return

    if fault:
        pump_off()
        set_rgb(1, 0, 1)

    elif not watering and val >= DRY_THRESHOLD:
        watering = True
        bursts = 1
        last_toggle = now
        pump_on()
        set_rgb(1, 0, 0)

    elif watering and val <= WET_THRESHOLD:
        watering = False
        last_toggle = now
        pump_off()
        set_rgb(0, 1, 0)

    elif watering:
        elapsed_s = time.ticks_diff(now, last_toggle) / 1000
        if elapsed_s < PUMP_ON_SECONDS:
            pump_on()
            set_rgb(1, 0, 0)
        elif elapsed_s < PUMP_ON_SECONDS + PUMP_REST_SECONDS:
            pump_off()
            set_rgb(1, 1, 0)
        elif bursts >= MAX_BURSTS:
            fault = True
            watering = False
            pump_off()
            set_rgb(1, 0, 1)
        else:
            bursts += 1
            last_toggle = now
            pump_on()
            set_rgb(1, 0, 0)

    else:
        pump_off()
        set_rgb(1, 1, 0)

    print("ADC:", val, "watering:", watering, "DRY:", DRY_THRESHOLD,
          "WET:", WET_THRESHOLD, "fault:", fault)


pump_off()
set_rgb(0, 0, 0)
load_config()

try:
    while True:
        try:
            step()
            # בזמן שאיבה בודקים כל חצי שנייה, כדי לעצור בזמן
            wait(0.5 if watering else LOOP_SLEEP_SECONDS)
        except Exception as e:
            pump_off()
            print("Loop error:", e)
            set_rgb(1, 0, 1)
            time.sleep(LOOP_SLEEP_SECONDS)
finally:
    pump_off()
