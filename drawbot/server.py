"""
DrawBot Server — Flask + WebSocket + pyserial bridge
Controls an Arduino UNO running GRBL-SCARA firmware for a DrawBot plotter.

HARDWARE NOTES:
- CNC Shield V3 with DRV8825 drivers (NOT A4988)
- DRV8825 requires $0>=5 (min 1.9µs step pulse). Auto-sent on connect.
- Default microstepping: 1/32 (all 3 jumpers inserted)
- Pen up/down via servo: G0 Z0 (up), G0 Z-1 (down)

NOTE: If servo does not respond, check whether VARIABLE_SPINDLE
is enabled in GRBL config.h — this swaps D11 and D12.
Pen up/down commands are G0 Z0 (up) and G0 Z-1 (down).
"""

import json
import time
import threading
import webbrowser
from queue import Queue, Empty

from flask import Flask, send_from_directory, jsonify, request
from flask_sock import Sock
import serial
import serial.tools.list_ports

# ─── App Setup ────────────────────────────────────────────────────────────────

app = Flask(__name__, static_folder="static")
sock = Sock(app)

# ─── Global State ─────────────────────────────────────────────────────────────

serial_lock = threading.Lock()
ser = None                       # serial.Serial instance
serial_thread = None             # background reader thread
response_queue = Queue()         # "ok" / "error:..." responses from GRBL
ws_clients = set()               # connected WebSocket clients
ws_clients_lock = threading.Lock()
running = True                   # controls the reader thread lifecycle


# ─── Helpers ──────────────────────────────────────────────────────────────────

ARDUINO_KEYWORDS = ["arduino", "usb serial", "ch340", "cp210", "usb2.0-serial",
                    "usb-serial", "genuino", "mega", "uno"]


def scan_ports():
    """Return a list of serial ports with device and description."""
    ports = serial.tools.list_ports.comports()
    return [{"device": p.device, "description": p.description} for p in ports]


def guess_arduino(ports):
    """Try to auto-detect the Arduino port from a list of port dicts."""
    for p in ports:
        desc_lower = p["description"].lower()
        if any(kw in desc_lower for kw in ARDUINO_KEYWORDS):
            return p["device"]
    return None


def broadcast(msg):
    """Send a message to every connected WebSocket client."""
    with ws_clients_lock:
        dead = set()
        for ws in ws_clients:
            try:
                ws.send(msg)
            except Exception:
                dead.add(ws)
        ws_clients -= dead


def connect_serial(port_name):
    """Open the serial connection and start the reader thread."""
    global ser, serial_thread

    with serial_lock:
        if ser and ser.is_open:
            ser.close()
            time.sleep(0.3)

        ser = serial.Serial(port_name, 115200, timeout=0.1)
        time.sleep(0.1)
        # Wake up GRBL
        ser.write(b"\r\n\r\n")
        time.sleep(2)
        ser.flushInput()

        # ── Auto-configure GRBL for this hardware ──
        # These settings match CarrasTec/DrawBot with DRV8825 at 1/32 microstepping.
        # The firmware defaults to $13=1 (inch reporting) — we switch to mm.
        grbl_init_commands = [
            b"$0=5\n",      # Step pulse ≥5µs (DRV8825 needs ≥1.9µs)
            b"$13=0\n",     # Report in mm, NOT inches (repo default is $13=1)
            b"$100=43.74\n",  # X steps/mm (21.87 × 2 for 1/32 microstepping)
            b"$101=43.74\n",  # Y steps/mm
            b"$102=320.0\n",  # Z steps/mm (servo, 160 × 2 for 1/32)
            b"$110=1500.0\n", # X max rate mm/min
            b"$111=1500.0\n", # Y max rate mm/min
            b"$112=200.0\n",  # Z max rate mm/min
            b"$120=10.0\n",   # X acceleration mm/sec²
            b"$121=10.0\n",   # Y acceleration mm/sec²
            b"$122=5.0\n",    # Z acceleration mm/sec²
        ]
        for cmd in grbl_init_commands:
            ser.write(cmd)
            time.sleep(0.1)
        time.sleep(0.3)
        ser.flushInput()

    # Start reader thread if not already running
    if serial_thread is None or not serial_thread.is_alive():
        serial_thread = threading.Thread(target=serial_reader, daemon=True)
        serial_thread.start()

    return port_name


def disconnect_serial():
    """Close the serial connection cleanly."""
    global ser
    with serial_lock:
        if ser and ser.is_open:
            ser.close()
        ser = None


# ─── Serial Reader Thread ────────────────────────────────────────────────────

def serial_reader():
    """Continuously read lines from serial and dispatch them."""
    global ser
    buf = b""
    while running:
        with serial_lock:
            if ser is None or not ser.is_open:
                pass
            else:
                try:
                    data = ser.read(256)
                    if data:
                        buf += data
                except (serial.SerialException, OSError):
                    broadcast("error:disconnected")
                    ser = None
                    buf = b""
                    continue

        # Process complete lines
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue

            if text.startswith("ok") or text.lower().startswith("error"):
                response_queue.put(text)
            elif text.startswith("<"):
                broadcast("status:" + text)
            elif text.lower().startswith("alarm"):
                broadcast("alarm:" + text)
                response_queue.put(text)   # also unblock any waiting sender
            elif text.lower().startswith("grbl"):
                broadcast("grbl:" + text)
            else:
                broadcast("msg:" + text)

        time.sleep(0.01)


# ─── HTTP Routes ──────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory("static", "index.html")


@app.route("/ports")
def list_ports():
    ports = scan_ports()
    arduino = guess_arduino(ports)
    return jsonify({"ports": ports, "suggested": arduino})


@app.route("/connect", methods=["POST"])
def connect():
    data = request.get_json(force=True)
    port_name = data.get("port")
    if not port_name:
        return jsonify({"error": "No port specified"}), 400
    try:
        connect_serial(port_name)
        return jsonify({"status": "connected", "port": port_name})
    except serial.SerialException as e:
        return jsonify({"error": str(e)}), 500


@app.route("/disconnect")
def disconnect():
    disconnect_serial()
    return jsonify({"status": "disconnected"})


@app.route("/status")
def status():
    global ser
    with serial_lock:
        if ser is None or not ser.is_open:
            return jsonify({"error": "not connected"}), 400
        try:
            ser.write(b"?\n")
        except (serial.SerialException, OSError):
            return jsonify({"error": "serial write failed"}), 500

    # Wait up to 300ms for a status response
    deadline = time.time() + 0.3
    while time.time() < deadline:
        try:
            msg = response_queue.get(timeout=0.05)
            if msg.startswith("<"):
                return msg, 200, {"Content-Type": "text/plain"}
            # Not a status response — put it back (rare edge case)
            response_queue.put(msg)
        except Empty:
            pass
    return jsonify({"error": "timeout"}), 504


# ─── WebSocket Handler ───────────────────────────────────────────────────────

@sock.route("/ws")
def websocket_handler(ws):
    global ser

    with ws_clients_lock:
        ws_clients.add(ws)

    try:
        while True:
            msg = ws.receive(timeout=60)
            if msg is None:
                break

            msg = msg.strip()

            # ── Real-time commands ──
            if msg == "CMD:!":
                with serial_lock:
                    if ser and ser.is_open:
                        ser.write(b"!\n")
                ws.send("ok")
                continue

            if msg == "CMD:~":
                with serial_lock:
                    if ser and ser.is_open:
                        ser.write(b"~\n")
                ws.send("ok")
                continue

            if msg == "CMD:RESET":
                with serial_lock:
                    if ser and ser.is_open:
                        ser.write(b"\x18")
                ws.send("ok")
                continue

            if msg == "CMD:?":
                with serial_lock:
                    if ser and ser.is_open:
                        ser.write(b"?\n")
                ws.send("ok")
                continue

            if msg.startswith("CMD:CONNECT:"):
                port_name = msg[len("CMD:CONNECT:"):]
                try:
                    connect_serial(port_name)
                    ws.send("connected:" + port_name)
                except serial.SerialException as e:
                    ws.send("error:" + str(e))
                continue

            # ── GCode line ──
            line = msg.split(";")[0].strip()  # strip comments
            if not line:
                ws.send("ok")
                continue

            with serial_lock:
                if ser is None or not ser.is_open:
                    ws.send("error:not connected")
                    continue
                try:
                    # Drain any stale responses
                    while not response_queue.empty():
                        try:
                            response_queue.get_nowait()
                        except Empty:
                            break
                    ser.write((line + "\n").encode("utf-8"))
                except (serial.SerialException, OSError):
                    ws.send("error:disconnected")
                    continue

            # Wait for acknowledgement (up to 10 seconds)
            try:
                resp = response_queue.get(timeout=10)
                ws.send(resp)
            except Empty:
                ws.send("error:timeout")

    except Exception:
        pass
    finally:
        with ws_clients_lock:
            ws_clients.discard(ws)


# ─── Main ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print()
    print("  ╔══════════════════════════════════════════╗")
    print("  ║   ✏️  DrawBot Server                      ║")
    print("  ║   Running at http://localhost:5000       ║")
    print("  ╚══════════════════════════════════════════╝")
    print()

    # Auto-open browser after a short delay
    threading.Timer(1.5, lambda: webbrowser.open("http://localhost:5000")).start()

    app.run(host="127.0.0.1", port=5000, threaded=True)
