# PerfectFlite Pnut Altimeter Data Tool

A Python command-line tool for downloading, saving, and graphing flight data from [PerfectFlite Pnut](http://www.perfectflite.com/pnut.html) altimeters via the USB-to-serial data transfer cable (DT4U).

## Requirements

- Python 3.7+
- PerfectFlite Pnut altimeter
- PerfectFlite DT4U USB-to-serial data transfer cable
- Linux, macOS, or Windows

## Installation

```bash
pip install -r requirements.txt
```

Or install dependencies manually:

```bash
pip install pyserial matplotlib
```

## Usage

```
python pnut.py [-p PORT] <command> [options]
```

The serial port is auto-detected if not specified. Use `-p` to set it manually (e.g. `-p /dev/ttyUSB0` on Linux, `-p COM3` on Windows).

### Commands

#### `info` — Device info and flight summary

Connects to the altimeter and displays device details and a summary of all stored flights.

```bash
python pnut.py info
python pnut.py -p /dev/ttyUSB0 info
```

Example output:

```
Device:       Pnut
Firmware:     v12
Serial:       4521
Flight slots: 0-5
Latest slot:  5

Flight summary:
  Slot 0: apogee 387 ft
  Slot 1: apogee 1204 ft
  Slot 2: apogee 562 ft
  Slot 3: apogee 843 ft
  Slot 4: apogee 1517 ft
  Slot 5: apogee 2103 ft <-- latest
```

#### `download` — Download flight data

Downloads flight data and saves it to CSV files.

```bash
# Download the latest flight
python pnut.py download

# Download a specific flight slot
python pnut.py download --slot 3

# Download all stored flights
python pnut.py download --all

# Download and immediately graph
python pnut.py download --graph

# Save files to a specific directory
python pnut.py download --output flights/

# Combine options
python pnut.py download --all --graph --output flights/
```

Options:

| Option | Description |
|--------|-------------|
| `-s`, `--slot N` | Download a specific flight slot number |
| `-a`, `--all` | Download all stored flights |
| `-g`, `--graph` | Display a graph after downloading |
| `-o`, `--output DIR` | Output directory for CSV files (default: current directory) |

#### `graph` — Graph a saved flight

Displays a three-panel plot (altitude, temperature, battery voltage) from a previously saved CSV file.

```bash
python pnut.py graph flight_slot3_20260321_164500.csv
```

The graph includes:
- **Altitude vs time** with annotated apogee (peak altitude and time)
- **Temperature vs time**
- **Battery voltage vs time**
- Flight metadata in the footer

#### `list` — List saved flight files

Lists all saved flight CSV files in a directory with a summary of each.

```bash
python pnut.py list
python pnut.py list --output flights/
```

Example output:

```
Saved flights in .:
  flight_slot3_20260321_164500.csv  |  slot 3  |  1820 samples  |  apogee 843 ft  |  2026-03-21T16:45:00
  flight_slot5_20260321_165012.csv  |  slot 5  |  2400 samples  |  apogee 2103 ft  |  2026-03-21T16:50:12
```

## CSV File Format

Each saved file contains metadata headers (prefixed with `#`) followed by the data:

```csv
# PerfectFlite Pnut Flight Data
# Device: Pnut
# Firmware: 12
# Flight Slot: 3
# Ground Altitude (ft MSL): 620
# Sample Count: 1820
# Sample Rate: 20 Hz
# Downloaded: 2026-03-21T16:45:00.123456

time_s,altitude_ft,temperature_c,voltage_v
0.000,0,23.50,9.0
0.050,2,23.50,9.0
0.100,8,23.45,9.0
...
```

| Column | Unit | Description |
|--------|------|-------------|
| `time_s` | seconds | Time since start of recording (derived from 20 Hz sample rate) |
| `altitude_ft` | feet AGL | Altitude above ground level |
| `temperature_c` | °C | On-board temperature sensor reading |
| `voltage_v` | volts | Battery voltage |

## Hardware Setup

1. Connect the DT4U USB cable to your computer.
2. Connect the JST end of the cable to the Pnut altimeter's data port.
3. The Pnut must be powered on (battery connected) for communication.
4. The altimeter should **not** be in flight-ready mode — it needs to be in data transfer mode.

### Finding your serial port

The tool auto-detects USB-serial ports, but if you need to find it manually:

- **Linux:** `ls /dev/ttyUSB*` (usually `/dev/ttyUSB0`)
- **macOS:** `ls /dev/tty.usb*` (usually `/dev/tty.usbserial-*`)
- **Windows:** Check Device Manager → Ports (usually `COM3` or similar)

On Linux, you may need to add your user to the `dialout` group for serial port access:

```bash
sudo usermod -aG dialout $USER
# Log out and back in for this to take effect
```

## Technical Details

### Serial Protocol

The Pnut uses a binary serial protocol (not ASCII text):

| Setting | Value |
|---------|-------|
| Baud rate | 57600 |
| Data bits | 8 |
| Parity | None |
| Stop bits | 1 |
| Logic level | 3.3V (handled by DT4U cable) |

### Protocol Commands

Connection is initiated by sending `0x0D` repeatedly until the device responds with `0x2A` (`*`).

| Command | Byte(s) | Response | Description |
|---------|---------|----------|-------------|
| Info | `0x69` | 2 bytes | Device ID + firmware version |
| Serial | `0x73` | 2 bytes | Device serial number |
| Flight slots | `0x66` | 2 bytes | First and last used slot numbers |
| Last flight | `0x67` | 1 byte | Most recent flight slot |
| Apogee | `0x61` + slot | 3 bytes | Peak altitude for a slot (big-endian) |
| Query flight | `0x71` + slot | 4 bytes | Ground altitude + sample count |
| Data block | `0x64` | 48 bytes | 16 samples of flight data |
| End transfer | `0x65` | 1 byte | Terminates download session |

### Data Encoding

Each sample is 6 bytes:

| Bytes | Format | Description |
|-------|--------|-------------|
| 0–2 | 24-bit signed big-endian | Altitude in feet AGL |
| 3–4 | 16-bit signed big-endian | Temperature × 100 (e.g. 2350 = 23.50°C) |
| 5 | unsigned byte | Battery voltage × 10 (e.g. 90 = 9.0V) |

- Sample rate: 20 Hz (one sample every 50 ms)
- Storage: up to 31 flights, ~9 minutes per flight
- Altitude resolution: 1 foot, up to 100,000 ft
- Data blocks are padded with `0xFF` if the last block is not full

### Device IDs

| ID | Device |
|----|--------|
| `0x01` | Pnut |
| `0x03` | StratoLogger CF |

## Troubleshooting

**"Could not connect to altimeter"**
- Check that the cable is plugged in at both ends
- Ensure the altimeter is powered on
- Try specifying the port manually with `-p`
- On Linux, check serial port permissions (see hardware setup above)

**"Permission denied" on serial port (Linux)**
- Add your user to the `dialout` group: `sudo usermod -aG dialout $USER`
- Or run with sudo (not recommended for regular use)

**No data in flight slot**
- The slot may have been erased or never recorded
- Use `info` command to see which slots have data

**Graph window doesn't appear**
- Ensure matplotlib is installed: `pip install matplotlib`
- On headless systems, you may need to set a matplotlib backend or save to file instead

## Acknowledgments

The serial protocol used by this tool was reverse-engineered by the model rocketry community. Key references:

- [Rocketry Forum: Connecting to PerfectFlite Pnut and StratoLogger CF](https://www.rocketryforum.com/threads/connecting-to-perfectflite-pnut-and-stratologger-cf-without-perfectflite-app.165078/)
- [PerfectFlite official site](http://www.perfectflite.com/)

## License

This project is provided as-is for the model rocketry community. Not affiliated with PerfectFlite.
