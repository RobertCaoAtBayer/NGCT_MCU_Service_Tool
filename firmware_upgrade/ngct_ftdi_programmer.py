"""
NGCT MCU firmware upgrade
Reset the  MCU via FTDI
Reset the FCM  via FTDI

"""
import os.path
import time
from typing import Tuple
# noinspection PyPackageRequirements
import ftd2xx as ftdi
# noinspection PyPackageRequirements
import tqdm
from enum import Enum

from mot_crc_sign import MotFile


INITIAL_COMM_RETRIES = 10

# FTDI specific -----------------------------------------------------------------------
FT_BITS_8 = 8
FT_BITS_7 = 7

FT_STOP_BITS_1 = 0
FT_STOP_BITS_2 = 2
FT_PARITY_NONE = 0
FT_PARITY_ODD = 1
FT_PARITY_EVEN = 2
FT_PARITY_MARK = 3
FT_PARITY_SPACE = 4

FT_FLOW_NONE = 0x0000
FT_FLOW_RTS_CTS = 0x0100
FT_FLOW_DTR_DSR = 0x0200
# noinspection SpellCheckingInspection
FT_FLOW_XON_XOFF = 0x0400

FT_PURGE_RX = 1
FT_PURGE_TX = 2

# FTDI specific end -----------------------------------------
#  Boot Mode Command Definitions
CMD_BITRATE_CAL     = 0x00
CMD_DEV_SELECT      = 0x10
CMD_DEV_INQ         = 0x20
CMD_CLOCKMODE_INQ   = 0x21
CMD_FREQMULT_INQ    = 0x22
# CMD_OPFREQ_INQ      = 0x23
CMD_CLOCKMODE       = 0x11
CMD_NEW_BITRATE     = 0x3F
CMD_PGM_TRANS       = 0x40
CMD_BOOT_INQ        = 0x4F

# Boot Mode Commands RX72T
CMD_DEVICE_TYPE = 0x38  # Device type acquisition
CMD_DEVICE_TYPE_RESPONSE_ERROR = 0xB8

CMD_ENDIAN_NOT = 0x36  # Notify MCU of endianness of data to be programmed

CMD_FRQ_SET = 0x32  # Frequency setting command
CMD_FRQ_SET_RESPONSE_ERROR = 0xB2  # Frequency setting command

CMD_BITRATE_SET = 0x34  # Bit-rate setting
CMD_BITRATE_SET_RESPONSE_ERROR = 0xB4

CMD_SYNC = 0x00  # Check whether MCU is ready to accept commands
CMD_SYNC_RESPONSE_ERROR = 0x80

CMD_ID_PROTECT_GET = 0x2C  # MCU will send enabled/disabled state of ID code protection for serial programmers
CMD_ID_PROTECT_GET_RESPONSE_ERROR = 0xAC  # ID code protection error, Status packet structure, error occurrence 1.

CMD_BLANK_CHECK = 0x10                      # see section 45.9.16 Blank Check Command
CMD_BLANK_CHECK_RESPONSE_ERROR = 0x90

CMD_ID_CHECK = 0x30  # Check whether ID code set in OSIS register matches ID code sent by host
CMD_BLOCK_ERASE = 0x12  # Erase a specified single block

CMD_AREA_ERASE = 0x50  # Erase the specified area successively, block by block in ascending order of addresses
CMD_AREA_ERASE_RESPONSE_ERROR = 0xD0

CMD_PROGRAMMING = 0x13  # Sets up the MCU for flash programming and specifies which area is to be programmed
CMD_PROGRAMMING_RESPONSE_ERROR = 0x93  # see Figure 45.40 Programming Command Transfer Sequence. Status packet structure, error occurrence 1.

CMD_READ = 0x15  # Read data from flash
CMD_READ_RESPONSE_ERROR = 0x95  # see Figure 45.41 Read Command Transfer Sequence. Status packet structure, error occurrence 1.

CMD_LOCK_BITS_SET = 0x22                    # Set lock bits for the user area
CMD_LOCK_BIT_GET = 0x23                     # MCU reports which parts of user area memory are locked
CMD_LOCK_BIT_EN = 0x24                      # Enable the lock bit function
CMD_LOCK_BIT_GET_RESPONSE_ERROR = 0xA2      # Lock bit setting error, Status packet structure, error occurrence


CMD_LOCK_BIT_DIS = 0x25  # Disable locking of user area
CMD_PROTECT_SET = 0x20  # Prohibit erase and other commands
CMD_ID_SET = 0x28  # Set ID code in the OSIS register
CMD_ID_GET = 0x2B  # Send ID code in OSIS register to host
CMD_BLOCK_CONN = 0x29  # Prohibit serial programmer connection
CMD_OFS_SET = 0x48  # Set OFS0 and OFS1 registers
CMD_OFS_GET = 0x49  # MCU reports value of OFS0 and OFS1
CMD_ENDIAN_SET = 0x4A  # Set endianness in MDE register
CMD_CHECKSUM_AREA = 0x4D  # Use simple addition to calculate the checksum in the specified area

# BootMode Response Definitions
RSP_BITRATE_ACK = 0x00
ACK = 0x06
RSP_DEV_INQ = 0x30
RSP_CLOCKMODE_INQ = 0x31
RSP_FREQMULT_INQ = 0x32
RSP_OPFREQ_INQ = 0x33
RSP_BITRATE_SET = 0xC1
RSP_ERROR = 0xFF


# Boot Mode Responses RX72T
# If status ok, MCU will send data/status packet with RES field equal to the original command code. Other RES = error

RX_SOD = 0x81     # SOD 81h Start of a packet (1 byte)
RX_ETB = 0x17     # ETB 17h End of a packet (1 byte)
RX_ETX = 0x03     # ETX 03h End of the last packet (1 byte)


# Boot Mode Error Codes RX72T
error_codes = {
    0xC0: "ERR_UNKNOWN_CMD",
    0xC1: "Package Error",      # C1h (packet error)
    0xC2: "Checksum Error",     # C2h (checksum error)
    0xC3: "Flow Error",         # C3h (flow error)
    0xE1: "ERR_ERASE",  # Not sure when this one fires
    0xD0: "Address Error.",             # D0h (address error)
    0xD1: "CMD_FRQ_SET. Input frequency error.",             # D1h (input frequency error)
    0xD2: "CMD_FRQ_SET. System clock frequency error.",      # D2h (system clock (ICLK) frequency error)
    0xD4: "ERR_BITRATE. Bit rate error.",                    # D4h (bit rate error)
    0xD7: "ERR_ENDIAN",  # Bad command packet in endian notification command
    0xDA: "Protection Error",           # DAh (protection error)
    0xDB: "ERR_ID_MISMATCH",
    0xDC: "CMD_SYNC. Serial programmer connection prohibition error",
    0xE0: "ERR_NON_BLANK",              # Returned by blank check command
    0xE2: "Program Error",              # E2h (program error)
    0xDD: "Lock-bit setting error",     # DDh (Lock-bit setting error)
}

# Programming Commands
CMD_SELECT_USER_MAT = 0x43
CMD_BOOT_PGM_INQ = 0x4F

# Expected UUIDs to be found in FCM and MCU firmware for automatic firmware identification
FCM_UUID = b"FCM5ba0d57ec36d41a09d5a89372bd6a908FCM"
# noinspection SpellCheckingInspection
MCU_UUID = b"MCU1926dfde382847758c65a44e41d372caMCU"
# noinspection SpellCheckingInspection
RX72M_MCU_UUID = b"MCUb22710b0a0bb4403a207bf1e9cb0d0cfFCM"  # RX72M MCU UUID - combine MCU with FCM

# todo check
status_code_dict = {  # # table 41.17
    0x11: "Waiting for device selection",
    0x12: "Waiting for clock mode selection",
    0x13: "Waiting for bit rate selection",
    0x1f: "Waiting for transit to program command(bit rate has been selected)",
    0x31: "Erase the user area/user boot area",
    0x3f: "Waiting for programming/erase command",
    0x4f: "Waiting for reception of programming data",
    0x5f: "Waiting for erase block specification"
}

# todo check
error_code_dict = {  # table 41.18
    0x00: "No error",
    0x11: "Checksum error",
    0x21: "Device code error",
    0x22: "Clock mode error",
    0x24: "Bit rate selection error",
    0x25: "Input frequency error",
    0x26: "Multiplication ratio error",
    0x27: "Operating frequency error",
    0x29: "Block number error",
    0x2A: "Address error",
    0x2B: "Data size error",
    0x51: "Erasure error",
    0x52: "Incomplete erasure error",
    0x53: "Programming error",
    0x54: "Selection error",
    0x80: "Command error",
    0xFF: "Bit rate adjustment confirmation error",
}

# Mux values for ng (same as centargo)
# noinspection DuplicatedCode
NGCT_MUX_MONITOR = 0x00
NGCT_MUX_PROGRAM_MCU = 0x01
NGCT_MUX_PROGRAM_FCM = 0x02
NGCT_MUX_UNUSED = 0x03

# Changed some of these since we don't invert anything on ng
NGCT_CBUS2_P00_MASK = 0x04  # // UBOOT and MD tied. Low to enter SCI boot mode
NGCT_CBUS3_RESET_MASK = 0x08  # // Reset on low
NGCT_MCU_CBUS_RESET_BITS = 0xF0 | NGCT_MUX_PROGRAM_MCU | NGCT_CBUS2_P00_MASK  # Should this hold UB low as well?
NGCT_MCU_CBUS_BOOT_BITS = 0xF0 | NGCT_MUX_PROGRAM_MCU | NGCT_CBUS3_RESET_MASK
NGCT_MCU_CBUS_RUN_BITS = 0xF0 | NGCT_MUX_MONITOR | NGCT_CBUS2_P00_MASK | NGCT_CBUS3_RESET_MASK
# noinspection PyRedeclaration
NGCT_MCU_CBUS_RESET_BITS = 0xF0 | NGCT_MUX_PROGRAM_MCU | NGCT_CBUS2_P00_MASK

NGCT_FCM_CBUS_RESET_BITS = 0xF0 | NGCT_MUX_PROGRAM_FCM | NGCT_CBUS2_P00_MASK
NGCT_FCM_CBUS_BOOT_BITS = 0xF0 | NGCT_MUX_PROGRAM_FCM | NGCT_CBUS3_RESET_MASK
NGCT_FCM_CBUS_RUN_BITS = 0xF0 | NGCT_MUX_PROGRAM_FCM | NGCT_CBUS2_P00_MASK | NGCT_CBUS3_RESET_MASK
CBUS_BIT_BANG = 0x20

default_ftdi_device_description = 'NGCT'

BOOT_DELAY_TIME_IN_SECONDS = 1  # 500ms - RX72T this should be at least 400ms # @ todo

FTDI_BAUD_RATE = 115200  # Go faster?
NGCT_FLASH_LINE_SIZE = 256  # bytes to write/verify at a time (don't change this!!!)


# noinspection DuplicatedCode
def get_ftdi_devices(description: str = default_ftdi_device_description) -> list:
    """
    return a list of device index
    """
    description = description.lower().encode("ascii")
    devices = []
    for did in range(ftdi.createDeviceInfoList()):
        dev = ftdi.getDeviceInfoDetail(did)
        print(dev["description"], dev)
        if dev["description"].lower() == description:
            devices.append(dev)
    return devices


def open_ftdi_device() -> ftdi.FTD2XX:
    devices = get_ftdi_devices()
    if len(devices) == 0:
        print("ERROR no FTDI devices are found")
        raise Exception("No FTDI devices found")

    device = ftdi.open(devices[0]['index'])  # assume the first device
    print("Open FTDI device", device)

    device.setBaudRate(FTDI_BAUD_RATE)
    device.setTimeouts(400, 50)  # set 50ms rx timeout, 50ms tx timeout
    device.setDataCharacteristics(FT_BITS_8, FT_STOP_BITS_1, FT_PARITY_NONE)
    device.setFlowControl(FT_FLOW_NONE)
    device.setBitMode(NGCT_MCU_CBUS_RUN_BITS, CBUS_BIT_BANG)
    return device


# noinspection DuplicatedCode
class Command:
    SOH = 0x01  # Start of packet
    ETX = 0x03  # End of packet

    @staticmethod
    def get_command_binary(data_array: bytearray) -> bytes:
        data = bytearray()
        data.append(Command.SOH)
        length = len(data_array)
        lh = (length & 0xffFF) >> 8
        ll = (length & 0xFF)
        data.append(lh)
        data.append(ll)
        total = lh + ll
        for b in data_array:
            data.append(b)
            total += b
        total -= 1  # take away 1
        total = ~total & 0xff
        data.append(total)
        data.append(Command.ETX)
        return bytes(data)

    @staticmethod
    def get_command_status(res: int) -> bytes:
        """
        :param res:
        :return: bytearray with format 0x81 <lh> <ll> <data_array> <sum> 0x03
        """
        # e.g. 81000132cd03
        data = bytearray()
        data.append(0x81)
        lh = 0x00
        ll = 0x01
        data.append(lh)
        data.append(ll)
        total = lh + ll
        data.append(res)
        total += res
        total -= 1  # take away 1
        total = ~total & 0xff
        data.append(total)
        data.append(0x03)
        return bytes(data)

    @staticmethod
    def get_simple_command(code: int, data: bytearray = None) -> bytes:
        cmd_array = bytearray()
        cmd_array.append(code)
        if data:
            cmd_array.extend(data)
        return Command.get_command_binary(cmd_array)

    # noinspection DuplicatedCode
    @staticmethod
    def get_dev_info_command():
        data = bytearray()
        data.append(Command.SOH)
        data.append(0x00)  # LNH
        data.append(0x01)  # LNL
        data.append(0x38)  # COM
        data.append(0xc7)  # sum
        data.append(Command.ETX)
        return data

    @staticmethod
    def get_endian_command(is_big: bool = False) -> bytearray:
        data = bytearray()
        data.append(0x00 if is_big else 0x01)
        return bytearray(Command.get_simple_command(0x36, data))


class DataPackage:
    def __init__(self, sod, lnl, lnh, res, data, sum_vals, etb_or_etx):
        self.sod = sod
        self.lnl = lnl
        self.lnh = lnh
        self.result = res
        self.data = data
        self.sum = sum_vals
        self.etb_or_etx = etb_or_etx

    @staticmethod
    def creat_data_package(res, data: bytearray, is_end: bool) -> 'DataPackage':
        length = len(data) + 1  # add 1 for res
        lnh = (length & 0xffFF) >> 8
        lnl = (length & 0xFF)
        total = lnl + lnh + res
        for b in data:
            total += b
        total -= 1  # take away 1
        total = ~total & 0xff
        end_bytes = (RX_ETX if is_end else RX_ETB).to_bytes(1, 'little')
        return DataPackage(RX_SOD, lnl, lnh, res, data, total, end_bytes)

    @staticmethod
    def read_response(ftdi_handle) -> 'DataPackage':
        header = ftdi_handle.read(4)
        sod = header[0]
        lnh = header[1]
        lnl = header[2]
        res = header[3]
        length = (lnh << 8) + lnl - 1  # Read only if data field is not empty
        if length:
            data = ftdi_handle.read(length)
        else:
            data = bytes()
        # print("reading length", length, data)
        _sum = int.from_bytes(ftdi_handle.read(1), byteorder='big')
        etb_or_etx = ftdi_handle.read(1)
        return DataPackage(sod, lnl, lnh, res, data, _sum, etb_or_etx)

    def to_bytes(self) -> bytes:
        data = bytearray()
        data.append(self.sod)
        data.append(self.lnh)
        data.append(self.lnl)
        data.append(self.result)
        if len(self.data):
            data.extend(self.data)
        data.append(self.sum)
        data.extend(self.etb_or_etx)
        return bytes(data)

    @staticmethod
    def check_err_code(code: int):
        if code in error_codes:
            print(error_codes[code])
            return True
        else:
            print("Unknown error code")
            return False

    def print(self):
        print("SOD 0x%0x" % self.sod,
              "RES: 0x%0x" % self.result,
              "Data(%d):" % len(self.data), self.data.hex(),
              "End: 0x%02x" % self.etb_or_etx[0])


class FlashMemoryArea(Enum):
    """
    Area (see section 45.9.18 Area Erase Command)
    00h (user area)
    10h (user boot area)
    20h (data area)
    """
    USER_AREA = 0x00
    USER_BOOT_AREA = 0x10
    DATA_AREA = 0x20


class MCUProgrammer:
    def __init__(self, ftdi_fh: ftdi.FTD2XX, is_mcu: bool, verbose=False):
        self.ftdi_fh = ftdi_fh
        self.is_mcu = is_mcu
        self.verbose = verbose
        print("FTDI Library version", ftdi.getLibraryVersion())
        print("FTDI driver version:", self.ftdi_fh.getDriverVersion())
        self.ftdi_fh.setBaudRate(FTDI_BAUD_RATE)
        self.ftdi_fh.setTimeouts(50, 50)  # set 50ms rx timeout, 50ms tx timeout
        self.ftdi_fh.setDataCharacteristics(FT_BITS_8, FT_STOP_BITS_1, FT_PARITY_NONE)
        self.ftdi_fh.setFlowControl(FT_FLOW_NONE)
        self.ftdi_fh.setBitMode(NGCT_MCU_CBUS_RUN_BITS, CBUS_BIT_BANG)

    def close(self):
        if self.ftdi_fh:
            self.ftdi_fh.close()
            self.ftdi_fh = None
            print("Close ftdi device")

    def __del__(self):
        self.close()


    def send_single_byte_command(self, command_byte):
        command_str = chr(command_byte).encode("ascii")
        self.ftdi_fh.write(command_str)

    def check_status_packet(self, res_good, res_bad):
        # It seems like error codes are simply the status ok code + 0x80. 
        response = DataPackage.read_response(self.ftdi_fh)
        if response.result == res_good:
            return True
        elif response.result == res_bad:
            print("here", response.data.hex())
            DataPackage.check_err_code(int.from_bytes(response.data, byteorder='big'))
            return False
        else:
            # Wrong RES code?
            print("Status packet error")
            return False

    def read_status_packet(self, res_good, res_bad) -> Tuple[bool, DataPackage]:
        response = DataPackage.read_response(self.ftdi_fh)
        if response.result == res_good:
            return True, response
        elif response.result == res_bad:
            DataPackage.check_err_code(int.from_bytes(response.data, byteorder='big'))
            return False, response
        else:
            # Wrong RES code?
            print("Status packet error")
            return False, response

    def reset(self):
        mode = CBUS_BIT_BANG
        mask = NGCT_MCU_CBUS_RESET_BITS
        self.ftdi_fh.setBitMode(mask, mode)
        time.sleep(0.5)
        mask = NGCT_FCM_CBUS_RESET_BITS
        self.ftdi_fh.setBitMode(mask, mode)
        time.sleep(0.5)
        mode = CBUS_BIT_BANG
        mask = NGCT_MCU_CBUS_RUN_BITS
        self.ftdi_fh.setBitMode(mask, mode)
        time.sleep(0.5)
        # Restore the default baud rate
        self.ftdi_fh.setBaudRate(FTDI_BAUD_RATE)
        print("Reset Completed")

    def set_mcu_mux(self):
        mode = CBUS_BIT_BANG
        mask = NGCT_MCU_CBUS_RUN_BITS
        self.ftdi_fh.setBitMode(mask, mode)
        time.sleep(0.5)
        # Restore the default baud rate
        self.ftdi_fh.setBaudRate(FTDI_BAUD_RATE)
        print("Set mcu MUX")

    def set_fcm_mux(self):
        mode = CBUS_BIT_BANG
        mask = NGCT_FCM_CBUS_RUN_BITS
        self.ftdi_fh.setBitMode(mask, mode)
        time.sleep(0.5)
        # Restore the default baud rate
        self.ftdi_fh.setBaudRate(FTDI_BAUD_RATE)
        print("Set mcu MUX")

    @staticmethod
    def compute_checksum(buffer):
        acc = 0
        for data in buffer:
            acc = data + acc
        acc &= 0xff
        acc = ~(acc - 1) & 0xff
        return acc

    def _step_1_bit_rate_adjustment(self) -> bool:
        # bit rate detection
        self.ftdi_fh.purge(FT_PURGE_RX)
        print("Step 1: Bit rate detection")
        for i in range(30):  # Try up to 30 times according to RX72T RM
            # User manual says to send 0x00 once for SCI, but it should be 3 times like USB boot mode.
            self.ftdi_fh.write(b"\x00\x00\x00")

            data = self.ftdi_fh.read(1)
            print("    bit-rate", i, len(data), data)
            if data == b'\x00':
                print("Automatic bit-rate adjustment successful. Retries = ", i)
                break

        # Check MCU can receive a test byte
        self.ftdi_fh.purge(FT_PURGE_RX)
        self.send_single_byte_command(0x55)
        time.sleep(0.05)
        data = self.ftdi_fh.read(1)  # see 0xf0ff
        if len(data) == 0:
            print("No response after automatic bit-rate adjustment")
            return False
        elif data == b'\xFF':
            print("Transmission error after bit-rate adjustment")
            return False
        elif data == b'\xC2':
            print("Successful initial communication")
            self.ftdi_fh.purge(FT_PURGE_RX)
            return True
        else:
            print("Unexpected response after bit-rate adjustment", data)
            return False

    # noinspection PyPep8Naming
    def get_device_signature(self, verbose=True) -> Tuple[bool,dict]:
        """
        Get the device signature
        """
        print("Getting device signature")
        CMD_DEVICE_SIGNATURE = 0x3A
        CMD_DEVICE_SIGNATURE_RESPONSE_ERROR = 0xBA
        cmd = Command.get_simple_command(CMD_DEVICE_SIGNATURE)
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        if not self.check_status_packet(CMD_DEVICE_SIGNATURE, CMD_DEVICE_SIGNATURE_RESPONSE_ERROR):
            return False, dict()
        cmd = Command.get_command_status(CMD_DEVICE_SIGNATURE)
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        response = DataPackage.read_response(self.ftdi_fh)
        if response.result != CMD_DEVICE_SIGNATURE:
            print("Error in device signature")
            return False, dict()
        result = {
            "DEV": response.data[0:16],
            "CF1": response.data[16],
            "CS1": int.from_bytes(response.data[17:21], 'big'),  # Size of the 8-kb-block portion of the user area in bytes
            "CN1": int.from_bytes(response.data[21:23], 'big'),  # Number of 8-kb blocks in the user area
            "CF2": response.data[23],                                  # 32 Kb block portion of the user area
            "CS2": int.from_bytes(response.data[24:28], 'big'),  # Size of the 32-kb-block portion of the user area in bytes
            "CN2": int.from_bytes(response.data[28:30], 'big'),  # Number of 32-kb blocks in the user area (2 bytes)
            "SP1": response.data[30],
            "SS1": int.from_bytes(response.data[31:35], 'big'),  # Reserved data (4 bytes)
            "SN1": int.from_bytes(response.data[35:37], 'big'),  # Reserved data (2 bytes)
            "CF3": response.data[37],                                    # Reserved data (1 byte)
            "CS3": int.from_bytes(response.data[38:42], 'big'),  # Reserved data (4 bytes)
            "CN3": int.from_bytes(response.data[42:44], 'big'),  # Reserved data (2 bytes)
            "UF1": response.data[44],                                     # 02h (user boot area)
            "US1": int.from_bytes(response.data[45:49], 'big'),  # Block size of the user boot area (in bytes; 4-byte value)
            "UN1": int.from_bytes(response.data[49:51], 'big'),  # Number of blocks in the user boot area (2 bytes)
            "DF1": response.data[51],                                     # 03h (data area)
            "DS1": int.from_bytes(response.data[52:56], 'big'),  # Block size of the data area (in bytes; 4-byte value)
            "DN1": int.from_bytes(response.data[56:58], 'big')  # Number of blocks in the data area (2 bytes)
        }

        if verbose:
            print("Device signature", response.data.hex(), len(response.data))
            for k, v in result.items():
                print("    ", k, v)

        return True, result

    def get_device_type_acquisition(self):
        """
        Make the MCU send the input frequency and system clock frequency (in Hz) supported by SCI boot mode
        """
        print("Getting device type info")
        cmd = Command.get_simple_command(CMD_DEVICE_TYPE)
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        if not self.check_status_packet(CMD_DEVICE_TYPE, CMD_DEVICE_TYPE_RESPONSE_ERROR):
            return False
        cmd = Command.get_command_status(CMD_DEVICE_TYPE)
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        response = DataPackage.read_response(self.ftdi_fh)
        expected_sum = 0xD7
        if (len(response.data) == 24) and (response.sum == expected_sum):
            code = response.data[0:8]
            osa = response.data[8:12]
            osi = response.data[12:16]
            cpa = response.data[16:20]
            cpi = response.data[20:24]
            print("Device type acquisition successful. Found", response.data)
            print("DEVICE type: ", code.hex(), code)
            print("DEVICE  OSA: ", int.from_bytes(osa, 'big'), "Hz (Maximum input frequency)")
            print("DEVICE  OSI: ", int.from_bytes(osi, 'big'), "Hz (Minimum input frequency)")
            print("DEVICE  CPA: ", int.from_bytes(cpa, 'big'), "Hz (Maximum system clock frequency)")
            print("DEVICE  CPI: ", int.from_bytes(cpi, 'big'), "Hz (Minimum system clock frequency)")
            return True
        else:
            print("Incorrect device type acquisition")
            return False

    def endian_notification_command(self):
        """
        Tell MCU of the endianness of the data to be programmed
        Perform this command after device type acquisition
        """
        cmd = Command.get_simple_command(CMD_ENDIAN_NOT, bytearray.fromhex("01"))  # 0x01 for little endian
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        if not self.check_status_packet(CMD_ENDIAN_NOT, 0xB6):
            return False
        print("Successful set to little endian mode")
        return True

    def frequency_setting_command(self):
        """
        On page 2155 of the RX72T manual, it says:
        "In boot mode (SCI interface) or boot mode (FINE interface),
        the HOCO runs at 16 MHz and the ICLK runs at 120 MHz,"

        Set the frequency of the oscillator and CPU in Hz
        Osc freq = 16 MHz
        Sys clock = 120 MHz

        """
        # Send command and check status packet -
        osc_freq = b"\x00\xF4\x24\x00"  # 16 MHz
        sys_freq = b"\x07\x27\x0E\x00"  # 120 MHz
        command_data = bytearray(osc_freq + sys_freq)
        cmd = Command.get_simple_command(CMD_FRQ_SET, command_data)
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        if not self.check_status_packet(CMD_FRQ_SET, CMD_FRQ_SET_RESPONSE_ERROR):
            # print("Frequency command status error")
            return False

        cmd = Command.get_command_status(CMD_FRQ_SET)
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        if not self.check_status_packet(CMD_FRQ_SET, CMD_FRQ_SET_RESPONSE_ERROR):
            print("Error in second status check")
            return False

        print("Frequency setting successful")
        return True
        # No need to set peripheral clock frequency in SCi boot mode, only usb boot?

    def bitrate_setting_command(self):
        """
        Change the bit-rate (in bps)
        """
        # TODO: Check if 2mb is ok on fcm

        # baud_rate_bytes = b"\x00\x00\x25\x80" # 9600 bps
        # baud_rate_bytes = b"\x00\x01\xC2\x00" # 115200 bps
        # baud_rate_bytes = b"\x00\x07\xA1\x20"   # 500000 bps
        # baud_rate_bytes = b"\x00\x0F\x42\x40"     # 1000000 bps
        baud_rate_bytes = b"\x00\x1E\x84\x80"  # 2000000 bps - firmware upgrade in 10 seconds yay?
        cmd = Command.get_simple_command(CMD_BITRATE_SET, bytearray(baud_rate_bytes))
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        if not self.check_status_packet(CMD_BITRATE_SET, CMD_BITRATE_SET_RESPONSE_ERROR):
            return False

        print("Adjusting FTDI bit-rate ", int.from_bytes(baud_rate_bytes, byteorder='big'), "bps")
        self.ftdi_fh.setBaudRate(int.from_bytes(baud_rate_bytes, byteorder='big'))
        return True

    def set_id_command(self):
        """
        Set the ID password
        """
        id_arr = b"\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF"
        cmd = Command.get_simple_command(0x30, bytearray(id_arr))
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        if not self.check_status_packet(0x30, 0xB0):
            return False

        return True

    def synchronization_command(self):
        """
        Synchronize communications after changing the bit-rate
        """
        cmd = Command.get_simple_command(CMD_SYNC)
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        if not self.check_status_packet(CMD_SYNC, CMD_SYNC_RESPONSE_ERROR):
            return False
        print("Successful communication synchronization")
        return True

    def erase_flash(self) -> bool:
        return self.erase_flash_area(FlashMemoryArea.USER_AREA)

    def write_flash_line(self, start_address: int, data: bytearray, block_size=1024, update_function=None) -> bool:
        """
        Write code block memory as per Figure 45.40 Programming Command Transfer Sequence
        :param start_address:
        :param data:
        :param block_size:
        :param update_function:
        :return: true on success. false on error.
        """
        if len(data) % block_size != 0:
            print("ERROR: write_flash_line() data length not multiple of block size")
            return False

        data = bytes(data)
        end_address = start_address + len(data) - 1
        address_bytes = start_address.to_bytes(4, 'big', signed=False)  # big endian address
        end_address_bytes = end_address.to_bytes(4, 'big', signed=False)  # big endian address
        print("Transferring to MCU block 0x%08x to 0x%08x" % (start_address, end_address))
        cmd = Command.get_simple_command(CMD_PROGRAMMING, bytearray(address_bytes + end_address_bytes))
        self.ftdi_fh.write(cmd)
        result, status_package = self.read_status_packet(CMD_PROGRAMMING, CMD_PROGRAMMING_RESPONSE_ERROR)
        if not result:
            print("ERROR: write_flash_line() error", status_package.to_bytes().hex())
            return False

        # create data package as multiple of 256 bytes:
        num_blocks = len(data) // block_size
        for i in tqdm.trange(num_blocks) if update_function is None else range(num_blocks):
            block_data = bytearray(data[i * block_size: (i + 1) * block_size])
            package = DataPackage.creat_data_package(CMD_PROGRAMMING, block_data, i == num_blocks - 1)
            self.ftdi_fh.write(package.to_bytes())
            time.sleep(0.01)  # too fast for the MCU or COM delay will help
            if update_function is not None:
                update_function(i, num_blocks)

            result, status_package = self.read_status_packet(CMD_PROGRAMMING, CMD_PROGRAMMING_RESPONSE_ERROR)
            if not result:
                print("ERROR: write_flash_line() error", status_package.to_bytes().hex())
                return False
        return True

    def read_flash_line(self, start_address: int, end_address: int) -> bytearray:
        """
        Read code  block memory Figure 45.41 Read Command Transfer Sequence
        :param start_address:
        :param end_address:
        :return: the read memory block
        """
        print("Reading back from MCU block 0x%08x to 0x%08x" % (start_address, end_address))
        read_flash_data = bytearray()

        address_bytes = start_address.to_bytes(4, 'big', signed=False)  # big endian address
        end_address_bytes = end_address.to_bytes(4, 'big', signed=False)  # big endian address
        cmd = Command.get_simple_command(CMD_READ, bytearray(address_bytes + end_address_bytes))
        self.ftdi_fh.write(cmd)

        result, status_package = self.read_status_packet(CMD_READ, CMD_READ_RESPONSE_ERROR)
        if not result:
            print("ERROR: read_flash_line() error", status_package.to_bytes().hex())
            return read_flash_data      # error

        iterator = tqdm.trange(start_address, end_address)
        while True:
            self.ftdi_fh.write(status_package.to_bytes())
            time.sleep(0.01)  # too fast for the MCU or COM delay will help
            result, data_package = self.read_status_packet(CMD_READ, CMD_READ_RESPONSE_ERROR)
            if not result:
                print("ERROR: read_flash_line() error", status_package.to_bytes().hex())
                break

            read_flash_data.extend(data_package.data)
            iterator.update(len(data_package.data))

            if data_package.etb_or_etx != RX_ETB.to_bytes(1, 'little'):
                print("done")
                break
        return read_flash_data

    def check_id_protection(self) -> bool:
        cmd = Command.get_simple_command(CMD_ID_PROTECT_GET)
        self.ftdi_fh.write(cmd)
        result, status_package = self.read_status_packet(CMD_ID_PROTECT_GET, CMD_ID_PROTECT_GET_RESPONSE_ERROR)
        if not result:
            print("ERROR: check_id_protection() error", status_package.to_bytes().hex())
            return False
        # print("ID Protection status", status_package.to_bytes().hex())
        self.ftdi_fh.write(status_package.to_bytes())
        time.sleep(0.01)
        result, data_package = self.read_status_packet(CMD_ID_PROTECT_GET, CMD_ID_PROTECT_GET_RESPONSE_ERROR)
        if not result:
            print("ERROR: check_lock_bit() data", status_package.to_bytes().hex())
            return False
        print("ID Protection data", data_package.data.hex())
        return data_package.data[0] == 0x00

    def check_lock_bit(self) -> bool:
        cmd = Command.get_simple_command(CMD_LOCK_BIT_GET)
        print("check_lock_bit", cmd.hex())
        self.ftdi_fh.write(cmd)

        result, status_package = self.read_status_packet(CMD_LOCK_BIT_GET, CMD_LOCK_BIT_GET_RESPONSE_ERROR)
        if not result:
            print("ERROR: check_lock_bit() status", status_package.to_bytes().hex())
            return False      # error
        print("Lock bit status", status_package.to_bytes().hex())
        self.ftdi_fh.write(status_package.to_bytes())
        time.sleep(0.01)  # too fast for the MCU or COM delay will help
        result, data_package = self.read_status_packet(CMD_LOCK_BIT_GET, CMD_LOCK_BIT_GET_RESPONSE_ERROR)
        if not result:
            print("ERROR: check_lock_bit() data", status_package.to_bytes().hex())
            return False

        # LB1: User area (65 bytes)
        # LB2: Reserved data (32 bytes)
        # LBU: Reserved data (1 byte)
        print("check_lock_bit LB1(65)", data_package.data[:65].hex())
        print("check_lock_bit LB2(32)", data_package.data[65:-1].hex())
        print("check_lock_bit LBU( 1)", data_package.data[-1:].hex())
        return True

    def blank_check_command(self, start_address: int, end_address: int) -> bool:
        """
        Check if the flash is blank
        """
        address_bytes = start_address.to_bytes(4, 'big', signed=False)  # big endian address
        end_address_bytes = end_address.to_bytes(4, 'big', signed=False)  # big endian address
        cmd = Command.get_simple_command(CMD_BLANK_CHECK, bytearray(address_bytes + end_address_bytes))
        self.ftdi_fh.write(cmd)
        time.sleep(0.1)
        response = DataPackage.read_response(self.ftdi_fh)
        if response.result == CMD_BLANK_CHECK:
            return True
        elif response.result == CMD_BLANK_CHECK_RESPONSE_ERROR:
            if int.from_bytes(response.data, byteorder='big') == 0xE0:   # is not blank
                return False
            else:
                #  other unexpect error error
                DataPackage.check_err_code(int.from_bytes(response.data, byteorder='big'))
                return False
        else:
            print("Status packet error")
            return False

    def erase_flash_area(self, area: FlashMemoryArea, update_function_cb = None) -> bool:
        print("Erase flash area", area.name)

        data_bytes = area.value.to_bytes(1, 'big', signed=False)  # big endian address
        cmd = Command.get_simple_command(CMD_AREA_ERASE, bytearray(data_bytes))
        self.ftdi_fh.write(cmd)

        print("Waiting for erase response (7-15 seconds)!")  # 30s is safe
        #
        start_time = time.time()
        for i in tqdm.trange(300) if update_function_cb is None else range(300):  # wait up to 30 seconds
            time.sleep(.1)  # takes a while
            bytes_available = self.ftdi_fh.getQueueStatus()
            if update_function_cb is not None:
                update_function_cb(i, 300)  # update every 50 steps

            if bytes_available >= 6:  # should be 6 bytes response
                end_time = time.time()
                elapsed_time = end_time - start_time
                print(f"\nErase time: {elapsed_time:.3} seconds")
                break

        result, status_package = self.read_status_packet(CMD_AREA_ERASE, CMD_AREA_ERASE_RESPONSE_ERROR)
        if not result:
            print("ERROR: erase_flash_area() data", status_package.to_bytes().hex())
            return False
        return True

    @staticmethod
    def set_serial_debug(ftdi_fh, is_mcu: bool, force_reset: bool):
        if force_reset:
            # Reset MCU or FCM
            print("Resetting")
            mode = CBUS_BIT_BANG
            mask = NGCT_MCU_CBUS_RESET_BITS if is_mcu else NGCT_FCM_CBUS_RESET_BITS
            ftdi_fh.setBitMode(mask, mode)
            time.sleep(0.1)

        # MCU run mode - Use run mode to connect MCU TX/RX on X0/Y0
        print("Enter run mode for MCU" if is_mcu else "Enter run mode for FCM")
        mode = CBUS_BIT_BANG
        mask = NGCT_MCU_CBUS_RUN_BITS if is_mcu else NGCT_FCM_CBUS_RUN_BITS
        ftdi_fh.setBitMode(mask, mode)
        time.sleep(0.1)

    def initialize_upgrade(self) -> bool:
        # Configure serial link
        print("Configure serial link")
        self.ftdi_fh.setBaudRate(9600)  # RX72T RM says 9600 only for initial
        self.ftdi_fh.setDataCharacteristics(FT_BITS_8, FT_STOP_BITS_1, FT_PARITY_NONE)
        self.ftdi_fh.setFlowControl(FT_FLOW_NONE)
        self.ftdi_fh.setTimeouts(20, 20)  # Set rx and tx timeout

        # Reset MCU
        print("Resetting")
        mode = CBUS_BIT_BANG
        mask = NGCT_MCU_CBUS_RESET_BITS if self.is_mcu else NGCT_FCM_CBUS_RESET_BITS
        self.ftdi_fh.setBitMode(mask, mode)
        time.sleep(0.1)

        # Enter SCI boot mode
        print("Enter SCI boot mode")
        mode = CBUS_BIT_BANG
        mask = NGCT_MCU_CBUS_BOOT_BITS if self.is_mcu else NGCT_FCM_CBUS_BOOT_BITS
        self.ftdi_fh.setBitMode(mask, mode)
        time.sleep(1)

        # MCU run mode - Use run mode to connect MCU TX/RX on X0/Y0
        print("Enter run mode")
        mode = CBUS_BIT_BANG
        mask = NGCT_MCU_CBUS_RUN_BITS if self.is_mcu else NGCT_FCM_CBUS_RUN_BITS
        self.ftdi_fh.setBitMode(mask, mode)
        time.sleep(0.1)
        bitrate_adj_res = self._step_1_bit_rate_adjustment()
        if not bitrate_adj_res:
            return False

        success = self.get_device_type_acquisition()
        if not success:
            return False
        success = self.endian_notification_command()
        if not success:
            return False
        success = self.frequency_setting_command()
        if not success:
            return False
        success = self.bitrate_setting_command()
        if not success:
            return False
        success = self.synchronization_command()
        if not success:
            return False

        # Check ID protection
        success = self.check_id_protection()
        if not success:
            print("ID protection error or the device is protected")
            return False

        time.sleep(0.1)

        success = self.set_id_command()
        if not success:
            print("Unable to guess ID")
            return False

        # If no errors to this point, ready for flashing.
        time.sleep(0.1)

        # Need to verify that the device is matching, however there is no device identification.
        # Our best bet is to check the flash size to be 1MB
        # result, signature = self.get_device_signature(verbose=False)
        # if not result:
        #     return False
        #
        # user_8k_size = signature['CS1'] * signature['CN1']
        # user_32k_size = signature['CS2'] * signature['CN2']
        # print("    8k blocks", signature['CN1'], signature['CS1'], user_8k_size)
        # print("    32k blocks", signature['CN2'], signature['CS2'], user_32k_size)
        # total = user_8k_size + user_32k_size
        # if total != MotFile.default_flash_size:
        #     print("ERROR: Flash size mismatch", total, MotFile.default_flash_size)
        #     print("The device signature contains:")
        #     for k, v in result.items():
        #         print("    ", k, v)
        #     return False

        # If no errors to this point, ready for flashing
        time.sleep(0.1)
        return True


# noinspection DuplicatedCode
def main():
    import argparse

    parser = argparse.ArgumentParser(description='NGCT MCU/FCM firmware tool. Version 2.0')
    parser.add_argument('--target', default="auto", choices=["auto", "mcu", "fcm", 'rx72m'], help='Target board. Enter either "mcu" or "fcm", or "auto" to auto-detect')
    parser.add_argument('--mot', default=None, type=str, help='The MCU .mot file(.mot)')
    parser.add_argument('--mcu_debug', action='store_true', help='Want to switch to mcu debug channel (use reset option)')
    parser.add_argument('--fcm_debug', action='store_true', help='Want to switch to fcm debug(use reset option)')
    parser.add_argument('--reset', action='store_true', help='Want to to reset. Only use with mcu_debug or fcm_debug options')
    parser.add_argument('--verify_only', action='store_true', help='Verify the mot file only (no upgrade)')
    parser.add_argument('--verify', action='store_true', help='Verify the mot file after firmware upgrade')
    parser.add_argument('--ftdi_device_description', type=str, default=default_ftdi_device_description, help="FTDI device description to match")
    parser.add_argument('--command_test', action='store_true', help='Send test command')
    args = parser.parse_args()

    device_description = args.ftdi_device_description if args.ftdi_device_description else default_ftdi_device_description
    devices = get_ftdi_devices(device_description)
    if len(devices) == 0:
        print("ERROR no FTDI devices are found")
        return False

    ftdi_file = ftdi.open(devices[0]['index'])  # assume the first device
    if args.mcu_debug or args.fcm_debug:
        is_mcu = args.mcu_debug
        MCUProgrammer.set_serial_debug(ftdi_file, is_mcu, args.reset)
        print("done")
        return True

    is_mcu = args.target == 'mcu'
    is_fcm = args.target == 'fcm'

    if args.mot:
        is_dual_bank = False  # for RX72M only
        # todo when is_dual_bank is true, the mot file must be RX72M dual bank, however does not work yet.
        mot_file = MotFile.load_file(filename=args.mot, is_rx72m=True, is_dual_bank=is_dual_bank)
        is_rx72m = mot_file.find_block(RX72M_MCU_UUID) != -1
        if is_rx72m:
            is_mcu = True
        else:  # If not RX72M, then check for MCU or FCM UUIDs
            mot_file = MotFile.load_file(filename=args.mot)
            if args.target == 'auto':
                is_mcu = -1 != mot_file.find_block(MCU_UUID)
                is_fcm = -1 != mot_file.find_block(FCM_UUID)
                print("Auto detected target. FCM: %d MCU: %d" % (is_fcm, is_mcu))

                if not is_mcu and not is_fcm:
                    print("ERROR: invalid firmware. Neither MCU nor FCM UUIDs found in the mot file.")
                    return False
                if is_mcu and is_fcm:
                    print("ERROR: invalid firmware. Both MCU and FCM UUIDs found in the mot file.")
                    return False

        if not is_mcu and not is_fcm and not is_rx72m:
            print("ERROR: Unknown target")
            return False
        target = "mcu" if is_mcu else "fcm"

        programmer = MCUProgrammer(ftdi_file, is_mcu)
        print("Loading {target} firmware {mot_file}" .format(target=target, mot_file=args.mot))
        if not programmer.initialize_upgrade():
            print("Fail to initialise boot mode")
            programmer.reset()
            return False

        if not programmer.erase_flash_area(FlashMemoryArea.USER_AREA):
            print("Fail to initialise boot mode")
            programmer.reset()
            return False

        programmer.write_flash_line(MotFile.default_flash_start_address, mot_file.get_flash_block(mot_file.get_start_address(), mot_file.get_flash_size()))

        if args.verify:
            print("Verifying {target}" .format(target=target))
            bytes_per_line = 128
            flash_data = programmer.read_flash_line(mot_file.default_flash_start_address, mot_file.default_flash_end_address)
            if mot_file.verify(flash_data):
                print("Verify passed")
            else:
                print("Verify failed")
                mot_file.dump("dump-original.txt", bytes_per_line=bytes_per_line)
                MotFile.dump_binary_array_as_hex("dump-mcu.txt", flash_data, bytes_per_line=bytes_per_line)

        print("Performing {target} reset..." .format(target=target))
        # Reset regardless the state of the firmware upgrade
        programmer.reset()
        return True

    if args.command_test:
        programmer = MCUProgrammer(ftdi_file, is_mcu)
        if not programmer.initialize_upgrade():
            return False

        # programmer.check_lock_bit()
        if not programmer.erase_flash_area(FlashMemoryArea.USER_AREA):
            return False
        block_size = 1024 * 8
        for i in range(MotFile.get_default_flash_size() // block_size):
            start_address = MotFile.default_flash_start_address + i * block_size
            end_address = start_address + block_size - 1
            blank = programmer.blank_check_command(start_address, end_address)
            print("blank_block[%d] " % i, "blank", blank)

        flash_data = programmer.read_flash_line(MotFile.default_flash_start_address, MotFile.default_flash_end_address)
        print("Read flash data", MotFile.get_default_flash_size(), "Expect size", len(flash_data))
        return True

    print("No action specified")
    return True


# Shared GUI progress bands. Erase finishes early inside a 30s poll, so it must not
# occupy the full 0-100 scale that flash programming then reuses.
_ERASE_PROGRESS_END = 15
_WRITE_PROGRESS_END = 99


def report_phase_progress(update_function, phase_start: int, phase_end: int, current: int, maximum: int) -> None:
    """Map one upgrade phase onto the shared 0-100 progress callback."""
    if update_function is None or maximum <= 0:
        return
    fraction = min(1.0, max(0.0, current / maximum))
    value = int(phase_start + (phase_end - phase_start) * fraction)
    update_function(value, 100)


# noinspection DuplicatedCode
def do_mcu_or_fcm_mot_upgrade(mot_filename, ftdi_file_handle=None, device_description=None, verify=False, update_function=None, dump_extract_filename=None) -> bool:
    if ftdi_file_handle is None:
        if device_description is None:
            device_description = default_ftdi_device_description
        if not os.path.exists(mot_filename):
            print("Invalid MOT filename", mot_filename)
            return False
        devices = get_ftdi_devices(device_description)
        if len(devices) == 0:
            print("ERROR no FTDI devices are found")
            return False
        ftdi_file = ftdi.open(devices[0]['index'])  # assume the first device
    else:
        ftdi_file = ftdi_file_handle

    is_dual_bank = False   # @todo for RX72M only but cannot use dual bank yet
    mot_file = MotFile.load_file(filename=mot_filename, is_rx72m=True, is_dual_bank=is_dual_bank)
    if dump_extract_filename is not None:
        mot_file.dump("extract-mot.txt", bytes_per_line=128)
    is_rx72m = mot_file.find_block(RX72M_MCU_UUID) != -1
    if is_rx72m:
        is_mcu = True   # RX72M is always MCU
    else: # If not RX72M, then check for MCU or FCM UUIDs
        mot_file = MotFile.load_file(filename=mot_filename, is_rx72m=False)

        is_mcu = -1 != mot_file.find_block(MCU_UUID)
        is_fcm = -1 != mot_file.find_block(FCM_UUID)
        print("Auto detected target. FCM: %d MCU: %d" % (is_fcm, is_mcu))

        if not is_mcu and not is_fcm:
            print("ERROR: invalid firmware. Neither MCU nor FCM UUIDs found in the mot file.")
            return False
        if is_mcu and is_fcm:
            print("ERROR: invalid firmware. Both MCU and FCM UUIDs found in the mot file.")
            return False

        if not is_mcu and not is_fcm:
            print("ERROR: Unknown target or invalid moto file")
            return False

    target = "mcu" if is_mcu else "fcm"
    programmer = MCUProgrammer(ftdi_file, is_mcu)
    print("Loading {target} firmware {mot_file}".format(target=target, mot_file=mot_filename))
    if not programmer.initialize_upgrade():
        print("Fail to initialise boot mode")
        programmer.reset()
        return False

    erase_progress = None
    write_progress = None
    if update_function is not None:
        def erase_progress(current, maximum, _update=update_function):
            report_phase_progress(_update, 0, _ERASE_PROGRESS_END, current, maximum)

        def write_progress(current, maximum, _update=update_function):
            report_phase_progress(_update, _ERASE_PROGRESS_END, _WRITE_PROGRESS_END, current, maximum)

    if not programmer.erase_flash_area(FlashMemoryArea.USER_AREA, update_function_cb=erase_progress):
        print("Fail to initialise boot mode")
        programmer.reset()
        return False
    if update_function is not None:
        update_function(_ERASE_PROGRESS_END, 100)

    programmer.write_flash_line(mot_file.get_start_address(),
                                mot_file.get_flash_block(mot_file.get_start_address(), mot_file.get_flash_size()),
                                update_function=write_progress)

    if verify:
        print("Verifying {target}".format(target=target))
        bytes_per_line = 128
        flash_data = programmer.read_flash_line(mot_file.get_start_address(), mot_file.get_end_address())
        if mot_file.verify(flash_data):
            print("Verify passed")
        else:
            print("Verify failed")
            mot_file.dump("dump-original.txt", bytes_per_line=bytes_per_line)
            MotFile.dump_binary_array_as_hex("dump-mcu.txt", flash_data, bytes_per_line=bytes_per_line)

    print("Performing {target} reset...".format(target=target))
    if update_function is not None:
        update_function(1, 1)  # complete
        time.sleep(1)

    # Reset regardless the state of the firmware upgrade
    programmer.reset()
    return True


if __name__ == '__main__':
    main()
