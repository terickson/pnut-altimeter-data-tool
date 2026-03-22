#!/usr/bin/env python3
"""
PerfectFlite Pnut Altimeter Data Tool

Connects to a PerfectFlite Pnut altimeter via USB-serial cable,
downloads flight data, saves to CSV, and can graph saved flights.

Protocol reverse-engineered from community documentation.
Serial settings: 57600 baud, 8N1
"""

import argparse
import csv
import math
import os
import struct
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import serial
except ImportError:
    print("Error: pyserial is required. Install with: pip install pyserial")
    sys.exit(1)


# --- Protocol Constants ---
BAUD_RATE = 57600
INIT_BYTE = 0x0D
INIT_ACK = 0x2A  # '*'

CMD_INFO = 0x69         # 'i' -> 2 bytes
CMD_FLIGHT_SLOTS = 0x66 # 'f' -> 2 bytes
CMD_LAST_FLIGHT = 0x67  # 'g' -> 1 byte
CMD_SERIAL = 0x73       # 's' -> 2 bytes
CMD_APOGEE = 0x61       # 'a' + slot -> 3 bytes
CMD_QUERY = 0x71        # 'q' + slot -> 4 bytes (Pnut)
CMD_DATA_BLOCK = 0x64   # 'd' -> 48 bytes (16 samples)
CMD_END = 0x65          # 'e' -> 1 byte

DEVICE_IDS = {0x01: "Pnut", 0x03: "StratoLogger CF"}
BYTES_PER_SAMPLE = 6
BLOCK_SIZE = 48  # fixed block size per protocol
SAMPLES_PER_BLOCK = BLOCK_SIZE // BYTES_PER_SAMPLE  # 8
SAMPLE_RATE = 20  # Hz


def sign_extend_24(val):
    """Convert unsigned 24-bit integer to signed."""
    if val & 0x800000:
        return val - 0x1000000
    return val


class PnutAltimeter:
    """Interface to PerfectFlite Pnut altimeter over serial."""

    def __init__(self, port, timeout=2):
        self.ser = serial.Serial(
            port=port,
            baudrate=BAUD_RATE,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=timeout,
        )
        time.sleep(0.1)  # let the port settle

    def close(self):
        if self.ser and self.ser.is_open:
            self.ser.close()

    def _read_bytes(self, count):
        """Read exactly count bytes, raise on timeout."""
        data = self.ser.read(count)
        if len(data) != count:
            raise IOError(
                f"Expected {count} bytes, got {len(data)} "
                f"(data: {data.hex() if data else 'empty'})"
            )
        return data

    def _send(self, *bytes_to_send):
        """Send raw bytes."""
        self.ser.write(bytes(bytes_to_send))

    def _init(self, verbose=False):
        """Send 0x0D until device responds with 0x2A. Must be called before each command."""
        self.ser.reset_input_buffer()
        for attempt in range(50):
            self._send(INIT_BYTE)
            time.sleep(0.05)
            if self.ser.in_waiting:
                resp = self.ser.read(self.ser.in_waiting)
                if INIT_ACK in resp:
                    return True
            if verbose and attempt % 10 == 9:
                print(".", end="", flush=True)
        return False

    def connect(self):
        """Test connection to the altimeter."""
        self.ser.reset_input_buffer()
        self.ser.reset_output_buffer()
        print("Connecting to altimeter...", end="", flush=True)
        if self._init(verbose=True):
            print(" connected!")
            return True
        print(" failed.")
        raise IOError(
            "Could not connect to altimeter. Check cable and power."
        )

    def _cmd(self, cmd_bytes, resp_len):
        """Re-init and send a command, return response bytes."""
        if not self._init():
            raise IOError("Lost connection to altimeter during command.")
        self.ser.write(cmd_bytes)
        time.sleep(0.05)
        return self._read_bytes(resp_len)

    def get_info(self):
        """Get device ID and firmware version."""
        data = self._cmd(bytes([CMD_INFO]), 2)
        device_id = data[0]
        firmware = data[1]
        return {
            "device_id": device_id,
            "device_name": DEVICE_IDS.get(device_id, f"Unknown (0x{device_id:02x})"),
            "firmware": firmware,
        }

    def get_serial_number(self):
        """Get device serial number."""
        data = self._cmd(bytes([CMD_SERIAL]), 2)
        return (data[0] << 8) | data[1]

    def get_flight_slots(self):
        """Get range of used flight slots. Returns (first, last)."""
        data = self._cmd(bytes([CMD_FLIGHT_SLOTS]), 2)
        return data[0], data[1]

    def get_last_flight(self):
        """Get slot number of the most recent flight."""
        data = self._cmd(bytes([CMD_LAST_FLIGHT]), 1)
        return data[0]

    def get_apogee(self, slot):
        """Get peak altitude in feet for a flight slot. Returns None if empty."""
        data = self._cmd(bytes([CMD_APOGEE, slot]), 3)
        val = (data[0] << 16) | (data[1] << 8) | data[2]
        if val == 0xFFFFFF:
            return None
        return val

    def download_flight(self, slot):
        """
        Download all flight data from a slot.
        Returns dict with ground_alt, samples list, etc.
        """
        # Query flight metadata (re-init + query)
        meta = self._cmd(bytes([CMD_QUERY, slot]), 4)

        ground_alt = struct.unpack(">h", meta[0:2])[0]  # signed 16-bit
        sample_count = (meta[2] << 8) | meta[3]

        if sample_count == 0 or sample_count == 0xFFFF:
            self._send(CMD_END)
            try:
                self._read_bytes(1)
            except IOError:
                pass
            return {"ground_alt": ground_alt, "sample_count": 0, "samples": []}

        num_blocks = math.ceil(sample_count / SAMPLES_PER_BLOCK)
        samples = []

        print(f"  Downloading {sample_count} samples ({num_blocks} blocks)...", end="", flush=True)
        for block_num in range(num_blocks):
            # Data blocks continue without re-init within a download session
            self._send(CMD_DATA_BLOCK)
            block = self._read_bytes(BLOCK_SIZE)

            samples_in_block = min(
                SAMPLES_PER_BLOCK, sample_count - block_num * SAMPLES_PER_BLOCK
            )
            for i in range(samples_in_block):
                offset = i * BYTES_PER_SAMPLE
                raw = block[offset : offset + BYTES_PER_SAMPLE]

                # Skip padding
                if raw == b"\xff" * BYTES_PER_SAMPLE:
                    continue

                alt_raw = (raw[0] << 16) | (raw[1] << 8) | raw[2]
                altitude = sign_extend_24(alt_raw)
                temp_raw = struct.unpack(">h", raw[3:5])[0]
                temperature = temp_raw / 100.0
                voltage = raw[5] / 10.0

                samples.append({
                    "altitude_ft": altitude,
                    "temperature_c": temperature,
                    "voltage_v": voltage,
                })

            if block_num % 10 == 9:
                print(".", end="", flush=True)

        # End transfer
        self._send(CMD_END)
        try:
            self._read_bytes(1)
        except IOError:
            pass  # end ack may not always come
        print(" done!")

        return {
            "ground_alt": ground_alt,
            "sample_count": sample_count,
            "samples": samples,
        }


def save_flight_csv(flight_data, info, slot, output_dir="."):
    """Save flight data to a CSV file. Returns the filename."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"flight_slot{slot}_{timestamp}.csv"
    filepath = os.path.join(output_dir, filename)

    os.makedirs(output_dir, exist_ok=True)

    with open(filepath, "w", newline="") as f:
        writer = csv.writer(f)
        # Header comments as metadata rows
        writer.writerow(["# PerfectFlite Pnut Flight Data"])
        writer.writerow([f"# Device: {info['device_name']}"])
        writer.writerow([f"# Firmware: {info['firmware']}"])
        writer.writerow([f"# Flight Slot: {slot}"])
        writer.writerow([f"# Ground Altitude (ft MSL): {flight_data['ground_alt']}"])
        writer.writerow([f"# Sample Count: {flight_data['sample_count']}"])
        writer.writerow([f"# Sample Rate: {SAMPLE_RATE} Hz"])
        writer.writerow([f"# Downloaded: {datetime.now().isoformat()}"])
        writer.writerow([])
        writer.writerow(["time_s", "altitude_ft", "temperature_c", "voltage_v"])

        for i, s in enumerate(flight_data["samples"]):
            t = i / SAMPLE_RATE
            writer.writerow([f"{t:.3f}", s["altitude_ft"], s["temperature_c"], s["voltage_v"]])

    return filepath


def load_flight_csv(filepath):
    """Load flight data from a previously saved CSV file."""
    metadata = {}
    times = []
    altitudes = []
    temperatures = []
    voltages = []

    with open(filepath, "r") as f:
        reader = csv.reader(f)
        for row in reader:
            if not row:
                continue
            if row[0].startswith("#"):
                # Parse metadata
                line = row[0].lstrip("# ")
                if ":" in line:
                    key, val = line.split(":", 1)
                    metadata[key.strip()] = val.strip()
                continue
            if row[0] == "time_s":
                continue  # header row
            times.append(float(row[0]))
            altitudes.append(float(row[1]))
            temperatures.append(float(row[2]))
            voltages.append(float(row[3]))

    return {
        "metadata": metadata,
        "times": times,
        "altitudes": altitudes,
        "temperatures": temperatures,
        "voltages": voltages,
    }


def graph_flight(filepath):
    """Load a CSV and display a graph of the flight data."""
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        print("Error: matplotlib is required for graphing. Install with: pip install matplotlib")
        sys.exit(1)

    data = load_flight_csv(filepath)
    if not data["times"]:
        print("No data points found in file.")
        return

    meta = data["metadata"]
    title = f"PerfectFlite {meta.get('Device', 'Pnut')} - Slot {meta.get('Flight Slot', '?')}"

    fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(12, 8), sharex=True)
    fig.suptitle(title, fontsize=14, fontweight="bold")

    # Altitude
    ax1.plot(data["times"], data["altitudes"], color="tab:blue", linewidth=1.2)
    ax1.set_ylabel("Altitude (ft AGL)")
    ax1.grid(True, alpha=0.3)
    peak_alt = max(data["altitudes"])
    peak_idx = data["altitudes"].index(peak_alt)
    peak_time = data["times"][peak_idx]
    ax1.annotate(
        f"Apogee: {peak_alt:.0f} ft @ {peak_time:.2f}s",
        xy=(peak_time, peak_alt),
        xytext=(peak_time + 1, peak_alt * 0.9),
        arrowprops=dict(arrowstyle="->", color="red"),
        fontsize=10,
        color="red",
    )

    # Temperature
    ax2.plot(data["times"], data["temperatures"], color="tab:orange", linewidth=1.2)
    ax2.set_ylabel("Temperature (\u00b0C)")
    ax2.grid(True, alpha=0.3)

    # Voltage
    ax3.plot(data["times"], data["voltages"], color="tab:green", linewidth=1.2)
    ax3.set_ylabel("Voltage (V)")
    ax3.set_xlabel("Time (seconds)")
    ax3.grid(True, alpha=0.3)

    ground_alt = meta.get("Ground Altitude (ft MSL)", "?")
    fig.text(
        0.99, 0.01,
        f"Ground: {ground_alt} ft MSL | Samples: {len(data['times'])} | Rate: {meta.get('Sample Rate', '20 Hz')}",
        ha="right", va="bottom", fontsize=8, color="gray",
    )

    plt.tight_layout()
    plt.show()


def cmd_download(args):
    """Download flight data from the altimeter."""
    alt = PnutAltimeter(args.port)
    try:
        alt.connect()

        info = alt.get_info()
        sn = alt.get_serial_number()
        print(f"Device: {info['device_name']} (firmware v{info['firmware']})")
        print(f"Serial: {sn}")

        first_slot, last_slot = alt.get_flight_slots()
        last_flight = alt.get_last_flight()
        print(f"Flight slots used: {first_slot}-{last_slot} (latest: {last_flight})")

        # Determine which slots to download
        if args.slot is not None:
            slots = [args.slot]
        elif args.all:
            slots = list(range(first_slot, last_slot + 1))
        else:
            slots = [last_flight]
            print(f"Downloading latest flight (slot {last_flight})...")

        saved_files = []
        for slot in slots:
            print(f"\nFlight slot {slot}:")
            apogee = alt.get_apogee(slot)
            if apogee is None:
                print("  Empty slot, skipping.")
                continue
            print(f"  Apogee: {apogee} ft")

            flight = alt.download_flight(slot)
            if not flight["samples"]:
                print("  No data in this slot, skipping.")
                continue

            print(f"  Ground altitude: {flight['ground_alt']} ft MSL")
            print(f"  Samples: {flight['sample_count']} ({flight['sample_count']/SAMPLE_RATE:.1f} seconds)")

            filepath = save_flight_csv(flight, info, slot, output_dir=args.output)
            saved_files.append(filepath)
            print(f"  Saved to: {filepath}")

        if saved_files and args.graph:
            for f in saved_files:
                graph_flight(f)

    finally:
        alt.close()


def cmd_info(args):
    """Show altimeter device info without downloading."""
    alt = PnutAltimeter(args.port)
    try:
        alt.connect()

        info = alt.get_info()
        sn = alt.get_serial_number()
        first_slot, last_slot = alt.get_flight_slots()
        last_flight = alt.get_last_flight()

        print(f"Device:       {info['device_name']}")
        print(f"Firmware:     v{info['firmware']}")
        print(f"Serial:       {sn}")
        print(f"Flight slots: {first_slot}-{last_slot}")
        print(f"Latest slot:  {last_flight}")

        print("\nFlight summary:")
        for slot in range(first_slot, last_slot + 1):
            apogee = alt.get_apogee(slot)
            marker = " <-- latest" if slot == last_flight else ""
            if apogee is None:
                print(f"  Slot {slot}: empty{marker}")
            else:
                print(f"  Slot {slot}: apogee {apogee} ft{marker}")

    finally:
        alt.close()


def cmd_graph(args):
    """Graph a previously saved CSV file."""
    graph_flight(args.file)


def cmd_list(args):
    """List saved CSV flight files in a directory."""
    output_dir = args.output
    files = sorted(Path(output_dir).glob("flight_slot*.csv"))
    if not files:
        print(f"No flight data files found in {output_dir}")
        return

    print(f"Saved flights in {output_dir}:")
    for f in files:
        data = load_flight_csv(str(f))
        meta = data["metadata"]
        n = len(data["times"])
        peak = max(data["altitudes"]) if data["altitudes"] else 0
        print(f"  {f.name}  |  slot {meta.get('Flight Slot', '?')}  |  "
              f"{n} samples  |  apogee {peak:.0f} ft  |  "
              f"{meta.get('Downloaded', '?')}")


def find_serial_port():
    """Try to find a likely serial port for the altimeter."""
    import serial.tools.list_ports
    ports = serial.tools.list_ports.comports()
    if not ports:
        return None
    # Show available ports
    print("Available serial ports:")
    for p in ports:
        print(f"  {p.device}  -  {p.description}")
    # Return first USB-serial adapter found
    for p in ports:
        if "USB" in p.description.upper() or "SERIAL" in p.description.upper():
            return p.device
    return ports[0].device if ports else None


def main():
    parser = argparse.ArgumentParser(
        description="PerfectFlite Pnut Altimeter Data Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
examples:
  %(prog)s download                       Download latest flight
  %(prog)s download --all                 Download all flights
  %(prog)s download --slot 3              Download flight slot 3
  %(prog)s download --graph               Download and immediately graph
  %(prog)s info                           Show device info and flight list
  %(prog)s graph flight_slot3_*.csv       Graph a saved flight
  %(prog)s list                           List saved flight files
""",
    )
    parser.add_argument(
        "-p", "--port",
        help="Serial port (e.g. /dev/ttyUSB0). Auto-detected if omitted.",
    )

    sub = parser.add_subparsers(dest="command", help="Command to run")

    # download
    dl = sub.add_parser("download", help="Download flight data from altimeter")
    dl.add_argument("-s", "--slot", type=int, help="Specific flight slot to download")
    dl.add_argument("-a", "--all", action="store_true", help="Download all flight slots")
    dl.add_argument("-o", "--output", default=".", help="Output directory for CSV files (default: current dir)")
    dl.add_argument("-g", "--graph", action="store_true", help="Graph flight after downloading")

    # info
    sub.add_parser("info", help="Show altimeter device info and flight summary")

    # graph
    gr = sub.add_parser("graph", help="Graph a saved flight CSV file")
    gr.add_argument("file", help="Path to flight CSV file")

    # list
    ls = sub.add_parser("list", help="List saved flight CSV files")
    ls.add_argument("-o", "--output", default=".", help="Directory to search (default: current dir)")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    # Auto-detect serial port for commands that need it
    if args.command in ("download", "info"):
        if not args.port:
            detected = find_serial_port()
            if detected:
                print(f"Auto-detected port: {detected}")
                args.port = detected
            else:
                print("Error: No serial port found. Specify with --port")
                sys.exit(1)

    if args.command == "download":
        cmd_download(args)
    elif args.command == "info":
        cmd_info(args)
    elif args.command == "graph":
        cmd_graph(args)
    elif args.command == "list":
        cmd_list(args)


if __name__ == "__main__":
    main()
