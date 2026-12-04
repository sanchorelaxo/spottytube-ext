#!/usr/bin/env python3
"""Windows side of the Spotykach USB transport: COM port, serial I/O, SysEx.

sk_usb.py holds the protocol and imports this on Windows only. Three things
differ from Linux:

  - The port. The Spotykach is one USB device (0483:5740) that Windows moves
    from the usbaudio driver (MIDI mode) to usbser (transfer mode) on the same
    device entry. Each entry keeps its COM name in the registry under
    Enum\\USB\\VID_0483&PID_5740\\<serial>\\Device Parameters\\PortName, and
    HARDWARE\\DEVICEMAP\\SERIALCOMM lists the COM ports that exist right now.
    Both are readable without administrator rights.
  - The serial port: CreateFileW on \\\\.\\COMn with comm timeouts, through
    ctypes, instead of a termios file.
  - The SysEx: winmm's midiOut/midiIn, the API Chrome's Web MIDI uses too.
    The reply is read into a MIDIHDR buffer that is polled, so there is no
    callback into Python from a driver thread.

Measured on Windows 11 (WAV.builder's diagnostics): the reply comes about
0.2 s after the SysEx, the MIDI ports go at about 0.3 s, and the COM port
appears at 1.2 to 1.5 s. The reply is sometimes lost when the MIDI port goes
first; the port disappearing then counts as the answer.

Stdlib only (tests/test_stdlib_only.py).
"""

from __future__ import annotations

import ctypes
import re
import time


class wintypes:
    """The Windows types used here, from plain ctypes types.

    ctypes.wintypes has failed to import on Linux, and the tests load this
    module on every system for its pure parts.
    """

    BYTE = ctypes.c_ubyte
    WORD = ctypes.c_uint16
    DWORD = ctypes.c_uint32
    UINT = ctypes.c_uint
    BOOL = ctypes.c_int
    WCHAR = ctypes.c_wchar
    HANDLE = ctypes.c_void_p
    LPVOID = ctypes.c_void_p
    LPCVOID = ctypes.c_void_p
    LPCWSTR = ctypes.c_wchar_p

# --- the COM port ------------------------------------------------------------

ENUM_USB = r"SYSTEM\CurrentControlSet\Enum\USB"
SERIALCOMM = r"HARDWARE\DEVICEMAP\SERIALCOMM"


def _subkeys(winreg, key):
    index = 0
    while True:
        try:
            yield winreg.EnumKey(key, index)
        except OSError:
            return
        index += 1


def _values(winreg, key):
    index = 0
    while True:
        try:
            yield winreg.EnumValue(key, index)
        except OSError:
            return
        index += 1


def active_com_ports():
    """The COM ports that exist right now, upper case (``{"COM5"}``)."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, SERIALCOMM) as key:
            return {str(value).upper() for _, value, _ in _values(winreg, key)}
    except OSError:
        return set()


def usb_port_names(vendor, product):
    """``{device instance: COM name}`` for every USB entry with these IDs.

    Includes entries for devices that are unplugged or in MIDI mode: Windows
    keeps the name an entry had the last time it was a serial port.
    """
    import winreg
    prefix = f"VID_{vendor:04X}&PID_{product:04X}"
    names = {}
    try:
        usb = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, ENUM_USB)
    except OSError:
        return names
    with usb:
        for device in _subkeys(winreg, usb):
            # A composite device adds &MI_nn per interface.
            if not device.upper().startswith(prefix):
                continue
            try:
                device_key = winreg.OpenKey(usb, device)
            except OSError:
                continue
            with device_key:
                for instance in _subkeys(winreg, device_key):
                    try:
                        with winreg.OpenKey(device_key,
                                            instance + r"\Device Parameters") as params:
                            port = winreg.QueryValueEx(params, "PortName")[0]
                    except OSError:
                        continue
                    if port:
                        names[f"{device}\\{instance}"] = str(port)
    return names


def _com_number(name):
    match = re.match(r"COM(\d+)$", name.upper())
    return int(match.group(1)) if match else 1 << 16


def present_ports(names, active):
    """The COM names in ``names`` that exist now, lowest number first."""
    return sorted({port for port in names.values() if port.upper() in active},
                  key=_com_number)


def serial_ports(vendor, product):
    """COM ports of present devices with these USB IDs, lowest first."""
    return present_ports(usb_port_names(vendor, product), active_com_ports())


# --- the serial port ---------------------------------------------------------

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
MAXDWORD = 0xFFFFFFFF
PURGE_TXCLEAR = 0x0004
PURGE_RXCLEAR = 0x0008

ERROR_FILE_NOT_FOUND = 2
ERROR_ACCESS_DENIED = 5
ERROR_INVALID_HANDLE = 6
ERROR_BAD_COMMAND = 22
ERROR_GEN_FAILURE = 31
ERROR_NO_SUCH_DEVICE = 433
ERROR_OPERATION_ABORTED = 995
ERROR_DEVICE_NOT_CONNECTED = 1167

#: What a port whose device left looks like from ReadFile and WriteFile.
DROP_ERRORS = (ERROR_ACCESS_DENIED, ERROR_INVALID_HANDLE, ERROR_BAD_COMMAND,
               ERROR_GEN_FAILURE, ERROR_NO_SUCH_DEVICE, ERROR_OPERATION_ABORTED,
               ERROR_DEVICE_NOT_CONNECTED, ERROR_FILE_NOT_FOUND)

#: Opening a port that only just appeared can fail for a moment: usbser is
#: still starting. Web Serial gets about 2 s for the same (usb-transfer).
OPEN_ATTEMPTS = 8
OPEN_RETRY = 0.25


class DCB(ctypes.Structure):
    _fields_ = [("DCBlength", wintypes.DWORD), ("BaudRate", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("wReserved", wintypes.WORD),
                ("XonLim", wintypes.WORD), ("XoffLim", wintypes.WORD),
                ("ByteSize", wintypes.BYTE), ("Parity", wintypes.BYTE),
                ("StopBits", wintypes.BYTE), ("XonChar", ctypes.c_char),
                ("XoffChar", ctypes.c_char), ("ErrorChar", ctypes.c_char),
                ("EofChar", ctypes.c_char), ("EvtChar", ctypes.c_char),
                ("wReserved1", wintypes.WORD)]


class COMMTIMEOUTS(ctypes.Structure):
    _fields_ = [("ReadIntervalTimeout", wintypes.DWORD),
                ("ReadTotalTimeoutMultiplier", wintypes.DWORD),
                ("ReadTotalTimeoutConstant", wintypes.DWORD),
                ("WriteTotalTimeoutMultiplier", wintypes.DWORD),
                ("WriteTotalTimeoutConstant", wintypes.DWORD)]


# DCB flag bits: binary mode, DTR and RTS held on. CDC ACM ignores the baud
# rate, but some firmware only sends while DTR is up, as Web Serial leaves it.
DCB_BINARY = 0x0001
DCB_DTR_ENABLE = 0x0010
DCB_RTS_ENABLE = 0x1000


_kernel32_cache = []


def _kernel32():
    if _kernel32_cache:
        return _kernel32_cache[0]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                              wintypes.HANDLE]
    k.CreateFileW.restype = wintypes.HANDLE
    k.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                           ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k.ReadFile.restype = wintypes.BOOL
    k.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
                            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k.WriteFile.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    k.GetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(DCB)]
    k.GetCommState.restype = wintypes.BOOL
    k.SetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(DCB)]
    k.SetCommState.restype = wintypes.BOOL
    k.SetCommTimeouts.argtypes = [wintypes.HANDLE, ctypes.POINTER(COMMTIMEOUTS)]
    k.SetCommTimeouts.restype = wintypes.BOOL
    k.SetupComm.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
    k.SetupComm.restype = wintypes.BOOL
    k.PurgeComm.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.PurgeComm.restype = wintypes.BOOL
    _kernel32_cache.append(k)
    return k


class PortError(OSError):
    """A Windows error on the COM port, with its code in ``winerror``."""

    def __init__(self, code, action, port, message=None):
        detail = ctypes.FormatError(code).strip() if code else "failed"
        super().__init__(message or f"{action} {port}: {detail}")
        self.winerror = code
        self.dropped = code in DROP_ERRORS


def device_path(port):
    """``\\\\.\\COM14``: COM10 and up only open by this name."""
    return port if port.startswith("\\\\.\\") else "\\\\.\\" + port


class WinSerial:
    """A COM port with the read/write/close shape of sk_usb.SerialPort.

    ``read(seconds)`` returns what has arrived as soon as anything has, or
    ``b""`` after ``seconds``: the comm timeouts below give ReadFile the same
    shape as select() on Linux.
    """

    def __init__(self, port, write_stall=5.0, attempts=OPEN_ATTEMPTS,
                 sleep=time.sleep):
        self.port = port
        self.path = device_path(port)
        self.write_stall = write_stall
        self.handle = None
        self._read_ms = None
        k = _kernel32()
        for attempt in range(1, attempts + 1):
            handle = k.CreateFileW(self.path, GENERIC_READ | GENERIC_WRITE, 0,
                                   None, OPEN_EXISTING, 0, None)
            if handle != INVALID_HANDLE_VALUE:
                self.handle = handle
                break
            code = ctypes.get_last_error()
            if attempt == attempts or code not in (
                    ERROR_FILE_NOT_FOUND, ERROR_ACCESS_DENIED, ERROR_GEN_FAILURE):
                if code == ERROR_ACCESS_DENIED:
                    raise PortError(code, "open", port, message=(
                        f"another program has the Spotykach's serial port "
                        f"({port}) open: close it (a WAV Builder tab, a serial "
                        f"monitor) and send again"))
                raise PortError(code, "can't open", port)
            sleep(OPEN_RETRY)
        try:
            self._configure()
        except OSError:
            self.close()
            raise

    def _configure(self):
        k = _kernel32()
        k.SetupComm(self.handle, 65536, 65536)
        dcb = DCB()
        dcb.DCBlength = ctypes.sizeof(DCB)
        if not k.GetCommState(self.handle, ctypes.byref(dcb)):
            raise PortError(ctypes.get_last_error(), "can't read the settings of", self.port)
        dcb.BaudRate = 115200
        dcb.ByteSize = 8
        dcb.Parity = 0
        dcb.StopBits = 0
        dcb.flags = DCB_BINARY | DCB_DTR_ENABLE | DCB_RTS_ENABLE
        if not k.SetCommState(self.handle, ctypes.byref(dcb)):
            raise PortError(ctypes.get_last_error(), "can't set up", self.port)
        k.PurgeComm(self.handle, PURGE_RXCLEAR | PURGE_TXCLEAR)
        self._timeouts(0)

    def _timeouts(self, read_ms):
        """Read: return at the first byte, or after ``read_ms``. Write: give up
        after ``write_stall`` without progress."""
        if read_ms == self._read_ms:
            return
        timeouts = COMMTIMEOUTS()
        timeouts.ReadIntervalTimeout = MAXDWORD
        if read_ms > 0:
            timeouts.ReadTotalTimeoutMultiplier = MAXDWORD
            timeouts.ReadTotalTimeoutConstant = read_ms
        timeouts.WriteTotalTimeoutConstant = int(self.write_stall * 1000)
        if not _kernel32().SetCommTimeouts(self.handle, ctypes.byref(timeouts)):
            raise PortError(ctypes.get_last_error(), "can't set timeouts on", self.port)
        self._read_ms = read_ms

    def write(self, data):
        """Write all of ``data``. Raises PortError (``.dropped`` when the
        device left) or TimeoutError when it stops taking bytes."""
        k = _kernel32()
        view = memoryview(bytes(data))
        while view:
            chunk = view[:65536].tobytes()
            done = wintypes.DWORD(0)
            if not k.WriteFile(self.handle, chunk, len(chunk), ctypes.byref(done), None):
                raise PortError(ctypes.get_last_error(), "can't write to", self.port)
            if done.value == 0:
                raise TimeoutError("spotykach stopped taking bytes")
            view = view[done.value:]

    def read(self, seconds):
        ms = max(0, min(int(seconds * 1000), MAXDWORD - 1))
        self._timeouts(ms)
        buffer = ctypes.create_string_buffer(65536)
        got = wintypes.DWORD(0)
        if not _kernel32().ReadFile(self.handle, buffer, len(buffer), ctypes.byref(got), None):
            raise PortError(ctypes.get_last_error(), "can't read from", self.port)
        return buffer.raw[:got.value]

    def close(self):
        if self.handle is not None:
            _kernel32().CloseHandle(self.handle)
            self.handle = None


# --- MIDI --------------------------------------------------------------------

CALLBACK_NULL = 0
MHDR_DONE = 0x00000001
MMSYSERR_NOERROR = 0
MMSYSERR_ALLOCATED = 4
MIDIERR_STILLPLAYING = 65


class MIDIOUTCAPSW(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD),
                ("vDriverVersion", wintypes.UINT), ("szPname", wintypes.WCHAR * 32),
                ("wTechnology", wintypes.WORD), ("wVoices", wintypes.WORD),
                ("wNotes", wintypes.WORD), ("wChannelMask", wintypes.WORD),
                ("dwSupport", wintypes.DWORD)]


class MIDIINCAPSW(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD),
                ("vDriverVersion", wintypes.UINT), ("szPname", wintypes.WCHAR * 32),
                ("dwSupport", wintypes.DWORD)]


class MIDIHDR(ctypes.Structure):
    pass


MIDIHDR._fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wintypes.DWORD),
                    ("dwBytesRecorded", wintypes.DWORD), ("dwUser", ctypes.c_size_t),
                    ("dwFlags", wintypes.DWORD), ("lpNext", ctypes.POINTER(MIDIHDR)),
                    ("reserved", ctypes.c_size_t), ("dwOffset", wintypes.DWORD),
                    ("dwReserved", ctypes.c_size_t * 8)]


_winmm_cache = []


def _winmm():
    if _winmm_cache:
        return _winmm_cache[0]
    w = ctypes.WinDLL("winmm")
    handle_p = ctypes.POINTER(wintypes.HANDLE)
    hdr_p = ctypes.POINTER(MIDIHDR)
    w.midiOutGetNumDevs.restype = wintypes.UINT
    w.midiInGetNumDevs.restype = wintypes.UINT
    w.midiOutGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.POINTER(MIDIOUTCAPSW), wintypes.UINT]
    w.midiInGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.POINTER(MIDIINCAPSW), wintypes.UINT]
    for name in ("midiOutOpen", "midiInOpen"):
        getattr(w, name).argtypes = [handle_p, wintypes.UINT, ctypes.c_size_t,
                                     ctypes.c_size_t, wintypes.DWORD]
    for name in ("midiOutPrepareHeader", "midiOutUnprepareHeader", "midiOutLongMsg",
                 "midiInPrepareHeader", "midiInUnprepareHeader", "midiInAddBuffer"):
        getattr(w, name).argtypes = [wintypes.HANDLE, hdr_p, wintypes.UINT]
    for name in ("midiOutReset", "midiOutClose", "midiInStart", "midiInStop",
                 "midiInReset", "midiInClose"):
        getattr(w, name).argtypes = [wintypes.HANDLE]
    for name in ("midiOutGetDevCapsW", "midiInGetDevCapsW", "midiOutOpen", "midiInOpen",
                 "midiOutPrepareHeader", "midiOutUnprepareHeader", "midiOutLongMsg",
                 "midiInPrepareHeader", "midiInUnprepareHeader", "midiInAddBuffer",
                 "midiOutReset", "midiOutClose", "midiInStart", "midiInStop",
                 "midiInReset", "midiInClose"):
        getattr(w, name).restype = wintypes.UINT
    _winmm_cache.append(w)
    return w


def midi_outputs():
    """``[(device id, name)]`` of the MIDI outputs Windows lists now."""
    w = _winmm()
    found = []
    for index in range(w.midiOutGetNumDevs()):
        caps = MIDIOUTCAPSW()
        if w.midiOutGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            found.append((index, caps.szPname))
    return found


def midi_inputs():
    """``[(device id, name)]`` of the MIDI inputs Windows lists now."""
    w = _winmm()
    found = []
    for index in range(w.midiInGetNumDevs()):
        caps = MIDIINCAPSW()
        if w.midiInGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            found.append((index, caps.szPname))
    return found


def find_named(ports, word):
    """The first ``(id, name)`` whose name holds ``word``, any case, or None.

    Windows may number a second device with the same name ("2- Spotykach").
    """
    for index, name in ports:
        if word.lower() in name.lower():
            return index, name
    return None


class MidiError(OSError):
    """A winmm call failed; ``in_use`` when another program holds the port."""

    def __init__(self, code, action, name):
        detail = ("another program has it open" if code == MMSYSERR_ALLOCATED
                  else f"winmm error {code}")
        super().__init__(f"can't {action} the {name} MIDI port: {detail}")
        self.code = code
        self.in_use = code == MMSYSERR_ALLOCATED


class MidiSession:
    """The device's MIDI output and input, opened to send SysEx and hear the reply.

    The reply lands in one prepared input buffer, read by polling its
    MHDR_DONE flag. Close it as soon as the reply is in: MIDI handles left
    open while the device leaves USB can wedge the Windows MIDI service
    (seen with Chrome, usb-transfer's enterTransferMode).
    """

    REPLY_BUFFER = 256

    def __init__(self, word="spotykach"):
        self.word = word
        self.out = None
        self.inp = None
        self._in_header = None
        self._in_data = None
        w = _winmm()
        output = find_named(midi_outputs(), word)
        if output is None:
            raise LookupError(word)
        self.name = output[1]
        handle = wintypes.HANDLE()
        code = w.midiOutOpen(ctypes.byref(handle), output[0], 0, 0, CALLBACK_NULL)
        if code != MMSYSERR_NOERROR:
            raise MidiError(code, "open", self.name)
        self.out = handle
        try:
            self._open_input()
        except OSError:
            self.close()
            raise

    def _open_input(self):
        w = _winmm()
        found = find_named(midi_inputs(), self.word)
        if found is None:
            return                   # send-only: the serial port still tells
        handle = wintypes.HANDLE()
        code = w.midiInOpen(ctypes.byref(handle), found[0], 0, 0, CALLBACK_NULL)
        if code != MMSYSERR_NOERROR:
            raise MidiError(code, "open", self.name)
        self.inp = handle
        self._in_data = ctypes.create_string_buffer(self.REPLY_BUFFER)
        header = MIDIHDR()
        header.lpData = ctypes.cast(self._in_data, ctypes.c_void_p)
        header.dwBufferLength = self.REPLY_BUFFER
        size = ctypes.sizeof(MIDIHDR)
        for call in (w.midiInPrepareHeader, w.midiInAddBuffer):
            code = call(self.inp, ctypes.byref(header), size)
            if code != MMSYSERR_NOERROR:
                raise MidiError(code, "listen on", self.name)
        self._in_header = header
        code = w.midiInStart(self.inp)
        if code != MMSYSERR_NOERROR:
            raise MidiError(code, "listen on", self.name)

    def send(self, data, timeout=1.0):
        """Send one SysEx message and wait until winmm has passed it on."""
        w = _winmm()
        payload = ctypes.create_string_buffer(bytes(data), len(data))
        header = MIDIHDR()
        header.lpData = ctypes.cast(payload, ctypes.c_void_p)
        header.dwBufferLength = len(data)
        size = ctypes.sizeof(MIDIHDR)
        code = w.midiOutPrepareHeader(self.out, ctypes.byref(header), size)
        if code != MMSYSERR_NOERROR:
            raise MidiError(code, "send to", self.name)
        try:
            code = w.midiOutLongMsg(self.out, ctypes.byref(header), size)
            if code != MMSYSERR_NOERROR:
                raise MidiError(code, "send to", self.name)
            deadline = time.monotonic() + timeout
            while not header.dwFlags & MHDR_DONE and time.monotonic() < deadline:
                time.sleep(0.005)
        finally:
            if w.midiOutUnprepareHeader(self.out, ctypes.byref(header), size) == MIDIERR_STILLPLAYING:
                w.midiOutReset(self.out)
                w.midiOutUnprepareHeader(self.out, ctypes.byref(header), size)

    def read(self, seconds):
        """The SysEx that has come in, or ``b""`` after ``seconds``."""
        if self._in_header is None:
            time.sleep(seconds)
            return b""
        deadline = time.monotonic() + seconds
        while True:
            header = self._in_header
            if header.dwFlags & MHDR_DONE and header.dwBytesRecorded:
                data = self._in_data.raw[:header.dwBytesRecorded]
                self._rearm()
                return data
            if time.monotonic() >= deadline:
                return b""
            time.sleep(0.01)

    def _rearm(self):
        """Hand the buffer back for the next message."""
        w = _winmm()
        size = ctypes.sizeof(MIDIHDR)
        header = self._in_header
        w.midiInUnprepareHeader(self.inp, ctypes.byref(header), size)
        header.dwFlags = 0
        header.dwBytesRecorded = 0
        w.midiInPrepareHeader(self.inp, ctypes.byref(header), size)
        w.midiInAddBuffer(self.inp, ctypes.byref(header), size)

    def present(self):
        """True while Windows still lists the device's MIDI output."""
        return find_named(midi_outputs(), self.word) is not None

    def close(self):
        w = _winmm()
        size = ctypes.sizeof(MIDIHDR)
        if self.inp is not None:
            w.midiInStop(self.inp)
            w.midiInReset(self.inp)          # returns the buffer, marked done
            if self._in_header is not None:
                w.midiInUnprepareHeader(self.inp, ctypes.byref(self._in_header), size)
            w.midiInClose(self.inp)
            self.inp = None
        if self.out is not None:
            w.midiOutReset(self.out)
            w.midiOutClose(self.out)
            self.out = None
