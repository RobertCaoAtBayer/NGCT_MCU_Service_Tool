"""
Dependencies: Python + numpy(pip install numpy)
    Tested with Python 3.7 

    Utility for CRC signing MCU mot files.
    The CRC calculation is copying from Os/ImaxOs/crc.c
    The input is a mot file the corresponding map file generated from
    building MCU source code with Renesas RX toolchain.

Usage example:
    python mot_crc_sign.py MCU_0.mot MCU.map --sys_crc_variable_name=_SystemCrc --out_mot MCU_gen.mot

NGCTMCU
Flash size = 0x100000 start at 0xFFF00000 to 0xFFFFFFFF
Not sure why the MOT to write to the RAM address every time? program ID?
ERROR: invalid start address 0x00120040 ffffffff
ERROR: invalid start address 0x00120048 ffffffff
ERROR: invalid start address 0x00120050 ffffffffffffffffffffffffffffffff
ERROR: invalid start address 0x00120060 ffffffffffffffffffffffffffffffff
ERROR: invalid start address 0x0012007c ffffffff

-cpu=
RAM=00000000-0001ffff,
FIX=00080000-00083fff,
FIX=00086000-00087fff,
FIX=00088000-0009ffff,
FIX=000a0000-000a3fff,
FIX=000a6000-000bffff,
FIX=000c0000-000dffff,
FIX=000e0000-000fffff,
ROM=00100000-00107fff,  # 32K data rom
RAM=00120040-0012007f,  # what is this??
  0x00120040 => see error above

FIX=007fb174-007fb177,
FIX=007fb17c-007fb17f,
FIX=007fb1e4-007fb1eb,
FIX=007fe000-007fffff,
RAM=00ffc000-00ffffff,
ROM=fff00000-ffffffff  # 1MB code rom 1048575



secure boot user program:
===============================
noprelink -output="rx72t_rsk_tsip_user_program.abs" -form=absolute -nomessage -vect=_undefined_interrupt_source_isr -list -show=all -optimize=symbol_delete
-rom=PFRAM=RPFRAM,D=R,D_1=R_1,D_2=R_2
-cpu=
RAM=00000000-0001ffff,
FIX=00080000-00083fff,
FIX=00086000-00087fff,
FIX=00088000-0009ffff,
FIX=000a0000-000a3fff,
FIX=000a6000-000bffff,
FIX=000c0000-000dffff,
FIX=000e0000-000fffff,
ROM=00100000-00107fff,
RAM=00120040-0012007f,
FIX=007fb174-007fb177,
FIX=007fb17c-007fb17f,
FIX=007fb1e4-007fb1eb,
FIX=007fe000-007fffff,
RAM=00ffc000-00ffffff,
ROM=fff00000-ffffffff

-stack -nologo

"""

from collections import defaultdict
import numpy as np
import hashlib

# Default flash address for Centago
# default_flash_start_address = np.uint32(0xFFF80000)
# default_flash_end_address = np.uint32(0xFFFFFFFF)
# flash_size = 0x80000  # 512KB

# Default flash address for NGCT fff00000-ffffffff
default_flash_start_address = np.uint32(0xfff00000)
default_flash_end_address = np.uint32(0xffffffff)
flash_size = 0x100000  # 1024KB


"""
CRC table from OS/ImaxOs/Crc.c
"""
crc32Table = [
    0x00000000,0x77073096,0xee0e612c,0x990951ba,0x076dc419,
    0x706AF48F,0xe963a535,0x9e6495a3,0x0edb8832,0x79dcb8a4,
    0xE0D5E91E,0x97d2d988,0x09b64c2b,0x7eb17cbd,0xe7b82d07,
    0x90bf1d91,0x1db71064,0x6ab020f2,0xf3b97148,0x84be41de,
    0x1adad47d,0x6ddde4eb,0xf4d4b551,0x83d385c7,0x136c9856,
    0x646ba8c0,0xfd62f97a,0x8a65c9ec,0x14015c4f,0x63066cd9,
    0xfa0f3d63,0x8d080df5,0x3b6e20c8,0x4c69105e,0xd56041e4,
    0xa2677172,0x3c03e4d1,0x4b04d447,0xd20d85fd,0xa50ab56b,
    0x35b5a8fa,0x42b2986c,0xdbbbc9d6,0xacbcf940,0x32d86ce3,
    0x45df5c75,0xdcd60dcf,0xabd13d59,0x26d930ac,0x51de003a,
    0xc8d75180,0xbfd06116,0x21b4f4b5,0x56b3c423,0xcfba9599,
    0xb8bda50f,0x2802b89e,0x5f058808,0xc60cd9b2,0xb10be924,
    0x2f6f7c87,0x58684c11,0xc1611dab,0xb6662d3d,0x76dc4190,
    0x01db7106,0x98d220bc,0xefd5102a,0x71b18589,0x06b6b51f,
    0x9fbfe4a5,0xe8b8d433,0x7807c9a2,0x0f00f934,0x9609a88e,
    0xe10e9818,0x7f6a0dbb,0x086d3d2d,0x91646c97,0xe6635c01,
    0x6b6b51f4,0x1c6c6162,0x856530d8,0xf262004e,0x6c0695ed,
    0x1b01a57b,0x8208f4c1,0xf50fc457,0x65b0d9c6,0x12b7e950,
    0x8bbeb8ea,0xfcb9887c,0x62dd1ddf,0x15da2d49,0x8cd37cf3,
    0xfbd44c65,0x4db26158,0x3ab551ce,0xa3bc0074,0xd4bb30e2,
    0x4adfa541,0x3dd895d7,0xa4d1c46d,0xd3d6f4fb,0x4369e96a,
    0x346ed9fc,0xad678846,0xda60b8d0,0x44042d73,0x33031de5,
    0xaa0a4c5f,0xdd0d7cc9,0x5005713c,0x270241aa,0xbe0b1010,
    0xc90c2086,0x5768b525,0x206f85b3,0xb966d409,0xce61e49f,
    0x5edef90e,0x29d9c998,0xb0d09822,0xc7d7a8b4,0x59b33d17,
    0x2eb40d81,0xb7bd5c3b,0xc0ba6cad,0xedb88320,0x9abfb3b6,
    0x03b6e20c,0x74b1d29a,0xead54739,0x9dd277af,0x04db2615,
    0x73dc1683,0xe3630b12,0x94643b84,0x0d6d6a3e,0x7a6a5aa8,
    0xe40ecf0b,0x9309ff9d,0x0a00ae27,0x7d079eb1,0xf00f9344,
    0x8708a3d2,0x1e01f268,0x6906c2fe,0xf762575d,0x806567cb,
    0x196c3671,0x6e6b06e7,0xfed41b76,0x89d32be0,0x10da7a5a,
    0x67dd4acc,0xf9b9df6f,0x8ebeeff9,0x17b7be43,0x60b08ed5,
    0xd6d6a3e8,0xa1d1937e,0x38d8c2c4,0x4fdff252,0xd1bb67f1,
    0xa6bc5767,0x3fb506dd,0x48b2364b,0xd80d2bda,0xaf0a1b4c,
    0x36034af6,0x41047a60,0xdf60efc3,0xa867df55,0x316e8eef,
    0x4669be79,0xcb61b38c,0xbc66831a,0x256fd2a0,0x5268e236,
    0xcc0c7795,0xbb0b4703,0x220216b9,0x5505262f,0xc5ba3bbe,
    0xb2bd0b28,0x2bb45a92,0x5cb36a04,0xc2d7ffa7,0xb5d0cf31,
    0x2cd99e8b,0x5bdeae1d,0x9b64c2b0,0xec63f226,0x756aa39c,
    0x026d930a,0x9c0906a9,0xeb0e363f,0x72076785,0x05005713,
    0x95bf4a82,0xe2b87a14,0x7bb12bae,0x0cb61b38,0x92d28e9b,
    0xe5d5be0d,0x7cdcefb7,0x0bdbdf21,0x86d3d2d4,0xf1d4e242,
    0x68ddb3f8,0x1fda836e,0x81be16cd,0xf6b9265b,0x6fb077e1,
    0x18b74777,0x88085ae6,0xff0f6a70,0x66063bca,0x11010b5c,
    0x8f659eff,0xf862ae69,0x616bffd3,0x166ccf45,0xa00ae278,
    0xd70dd2ee,0x4e048354,0x3903b3c2,0xa7672661,0xd06016f7,
    0x4969474d,0x3e6e77db,0xaed16a4a,0xd9d65adc,0x40df0b66,
    0x37d83bf0,0xa9bcae53,0xdebb9ec5,0x47b2cf7f,0x30b5ffe9,
    0xbdbdf21c,0xcabac28a,0x53b39330,0x24b4a3a6,0xbad03605,
    0xcdd70693,0x54de5729,0x23d967bf,0xb3667a2e,0xc4614ab8,
    0x5d681b02,0x2a6f2b94,0xb40bbe37,0xc30c8ea1,0x5a05df1b,
    0x2d02ef8d
]

def calc_crc_arr(bytes_arr, crc, reversed_output):
    """
    Calculate CRC value matching the MCU implementation of
        uint32_t getCrc32(uint32_t crc, const void *data, uint32_t dataLen)
    :param bytes_arr: byte array
    :param crc: the initial crc value
    :param reversed_output: True if the output should be reversed
    :return:
    """
    d1 = np.uint32(crc)
    for val in bytes_arr:
        d1 = np.uint32(crc32Table[(val ^ d1) & 0xff] ^ (d1 >> 8))

    if not reversed_output:
        return d1
    # reverse the bytes order
    bs = int(d1).to_bytes(4, byteorder="big")
    reversed_d1 = int.from_bytes(reversed(bs), byteorder="big")
    return np.uint32(~reversed_d1 & 0xffFFffFF)                     # invert the bits

def calc_sha_arr(bytes_arr, m: hashlib.sha256):
    if isinstance(bytes_arr, np.ndarray):
        m.update(bytes_arr.tobytes())
    else:
        m.update(bytes(bytes_arr))
    return np.frombuffer(m.digest(), dtype=np.uint8).copy()

RX_72M_start_address = 0xFFC00000
RX_72M_flash_size = 0x400000  # 4x1024KB
RX_72M_RAM_ADDRESS_RANGE = 0xfe7f5d00, 0xfe7f5d7f

RX_72T_flash_start_address = 0xfff00000
RX_72T_flash_size = 0x100000  # 1024KB
RX_72T_RAM_ADDRESS_RANGE = 0xfe7f5d00, 0xfe7f5d7f  # todo check if this is correct for RX72T

class MotFile:
    # Default flash address for NGCT-MCU and MCU RX72T fff00000-ffffffff
    default_flash_start_address = 0xffc00000
    default_flash_end_address = 0xffffffff

    @classmethod
    def get_default_flash_size(cls):
        return cls.default_flash_end_address - cls.default_flash_start_address + 1

    def __init__(self, start_address:int, end_address:int, ram_range: tuple[int, int]):
        self.keys = defaultdict(int)
        self._lines = []
        self.line_addresses = []
        self._start_address = start_address
        self._end_address = int(end_address)
        self._flash_size = self._end_address - self._start_address + 1
        print("Flash size = 0x%0X start at 0x%08X to 0x%08X" % (self._flash_size, self._start_address, self._end_address))
        self._mem = bytearray(b'\xff') * self._flash_size    # create array of size and fill with 0xff
        self._first_address = self._end_address
        self._min_invalid_address = self._end_address + 1
        self._ram_min, self.ram_max = ram_range

    @staticmethod
    def get_rx72m_instance(is_dual_bank: bool):
        size = RX_72M_flash_size
        start_address = RX_72M_start_address
        if is_dual_bank:
            # using the upper half of the flash address space
            # Flash size = 0x200000 start at 0xFFE00000 to 0xFFFFFFFF
            size = size // 2
            start_address = RX_72M_start_address + size
            print("Dual bank mode, using bank 1 flash start address 0x%08X size 0x%X" % (start_address, size))

        return MotFile(start_address, start_address + size - 1, RX_72M_RAM_ADDRESS_RANGE)

    @staticmethod
    def get_rx72t_instance():
        return MotFile(RX_72T_flash_start_address, RX_72T_flash_start_address + RX_72T_flash_size - 1, RX_72T_RAM_ADDRESS_RANGE)

    def get_start_address(self):
        return int(self._start_address)
    def get_end_address(self):
        return int(self._end_address)

    def get_flash_size(self):
        return int(self._flash_size)

    def verify(self, flash_data: bytearray) -> bool:
        """
        Verify the flash data with the memory content
        :param flash_data: the flash data to verify
        :return: True if the flash data is the same as the memory content
        """
        if len(flash_data) != len(self._mem):
            return False
        for i, x in enumerate(flash_data):
            if x != self._mem[i]:
                print("First difference at address 0x%08x %02X != %02X" % (i, x, self._mem[i]))
                return False
        return True

    def get_flash_block(self, block_address, size) -> bytearray:
        offset = block_address - self._start_address
        return self._mem[offset: offset + size]

    def calc_crc(self, sys_crc_variable_address, skipped_bytes=4):
        offset = sys_crc_variable_address - self._start_address
        if offset < 0 or offset >= self._flash_size:
            print("ERROR: SHA256 variable address 0x%08x is outside flash range 0x%08x-0x%08x" %
                  (sys_crc_variable_address, self._start_address, self._end_address))
            exit(1)
        m = hashlib.sha256()
        before_mem = self._mem[:offset]
        after_mem = self._mem[offset + skipped_bytes:]
        calc_sha_arr(before_mem, m)
        calc_sha_arr(after_mem, m)
        return np.frombuffer(m.digest(), dtype=np.uint8).copy()

    # update data rom memory with the given address and bytes array
    def _update_mem(self, address, bytes_data):
        if address < self._start_address or address > self._end_address:
            if self._ram_min <= address <= self.ram_max:
                # print("MOT WARNING: writing to RAM address 0x%08x %s" % (address, bytes_data.hex()))
                return True
            # some data is written outside the flash address
            # print("MOT WARNING: invalid start address 0x%08x %s" % (address, bytes_data.hex()))
            if address < self._min_invalid_address:
                self._min_invalid_address = address
                print("MOT WARNING: min invalid address at 0x%08X" % self._min_invalid_address)
            # print("0x%08X + 0x%08X" % (address, address + len(bytes_data)))
            return True

        if address < self._first_address:
            self._first_address = address
        # print("good 0x%08x %s" % (address, bytes_data.hex()))
        end = address + len(bytes_data)
        if end > self._end_address + 1:
            print("MOT ERROR: invalid end address 0x%08x" % end)
            print("       start address 0x%08x + %d" % (address, len(bytes_data)))
            return False

        offset = address - self._start_address
        for i, x in enumerate(bytes_data):
            self._mem[i + offset] = x

        return True

    def process_line(self, line):
        if line[0] != "S":
            print("MOT error at line", line)
            exit(1)

        fmt = line[1]
        self.keys[line[0:2]] += 1
        self._lines.append(line)

        bytes_data = bytearray.fromhex(line[2:])
        offset = 0

        if fmt == '0':
            address = 0
        elif fmt == '1' or fmt == '9':
            address = (bytes_data[1] << 8) + bytes_data[2]
            offset = 3
        elif fmt == '2' or fmt == '8':
            address = (bytes_data[1] << 16) + (bytes_data[2] << 8) + bytes_data[3]
            offset = 4
        elif fmt == '3' or fmt == '7':
            address = (bytes_data[1] << 24) + (bytes_data[2] << 16) + (bytes_data[3] << 8) + bytes_data[4]
            offset = 5
        else:
            print("Bad format:", line)
            exit(1)

        total = np.uint32(0)
        for x in bytes_data[:-1]:
            total += np.uint32(x)
        cs = np.bitwise_not(total) & 0xff
        if cs != bytes_data[-1]:
            print("MOT Error: invalid checksum", line)
            exit(1)

        if fmt in "123":
            rom_bytes = bytes_data[offset:-1]
            if not self._update_mem(address, rom_bytes):
                print("MOT Error at line", line)
                exit(1)

            idx = len(self._lines) - 1
            self.line_addresses.append((address, address + len(rom_bytes), idx))

    @staticmethod
    def load_file(filename, is_rx72m: bool = False, is_dual_bank: bool = False) -> 'MotFile':
        fh = open(filename)
        if is_rx72m:
            mot = MotFile.get_rx72m_instance(is_dual_bank=is_dual_bank)
        else:
            mot = MotFile.get_rx72t_instance()
        for line in fh:
            line = line.strip()
            mot.process_line(line)

        size = mot._end_address - mot._first_address
        print("MOT: First address 0x%08x size %d bytes %.3f(kb)" % (mot._first_address, size, size / 1024))
        return mot

    def find_block(self,  block: bytes) -> int:
        """
        Find the in the programming
        :param block:
        :return:
        """
        return self._mem.find(block)

    def count_if(self, val):
        c = 0
        for v in self._mem:
            if v == val:
                c += 1
        return c

    def dump(self, filename, bytes_per_line=64):
        self.dump_binary_array_as_hex(filename, self._mem, bytes_per_line)

    @staticmethod
    def dump_binary_array_as_hex(filename, mem: bytearray, bytes_per_line=64):
        """dump binary data to a file"""
        print("Dumping rom to %s..." % filename)
        with open(filename, "w") as fh:
            rows = (len(mem) + bytes_per_line - 1) // bytes_per_line
            addr = 0
            for _ in range(rows):
                arr = ["%02X" % x for x in mem[addr: addr + bytes_per_line]]
                fh.write("".join(arr))
                fh.write("\n")
                addr += bytes_per_line

    def update_crc(self, address, data):
        data = bytes(data)
        end_address = address + len(data)

        # update backing memory
        if not self._update_mem(address, data):
            return False

        for start, end, idx in self.line_addresses:
            # no overlap with this S-record
            if end <= address or start >= end_address:
                continue

            line = self._lines[idx]
            fmt = line[1]
            bytes_data = bytearray.fromhex(line[2:])

            if fmt == '1':
                rec_start = (bytes_data[1] << 8) + bytes_data[2]
                offset = 3
            elif fmt == '2':
                rec_start = (bytes_data[1] << 16) + (bytes_data[2] << 8) + bytes_data[3]
                offset = 4
            elif fmt == '3':
                rec_start = ((bytes_data[1] << 24)
                             + (bytes_data[2] << 16)
                             + (bytes_data[3] << 8)
                             + bytes_data[4])
                offset = 5
            else:
                continue

            rec_data_len = len(bytes_data) - offset - 1
            rec_end = rec_start + rec_data_len

            overlap_start = max(address, rec_start)
            overlap_end = min(end_address, rec_end)

            if overlap_start >= overlap_end:
                continue

            src_start = overlap_start - address
            dst_start = offset + (overlap_start - rec_start)
            patch_len = overlap_end - overlap_start
            bytes_data[dst_start:dst_start + patch_len] = data[src_start:src_start + patch_len]
            total = np.uint32(0)
            for x in bytes_data[:-1]:
                total += np.uint32(x)
            bytes_data[-1] = np.bitwise_not(total) & 0xff

            self._lines[idx] = "".join([line[:2]] + [f"{v:02X}" for v in bytes_data])

        return True

    def output_mot(self, filename):
        print("Creating", filename)
        with open(filename, "w") as fh:
            for line in self._lines:
                fh.write(line)
                fh.write("\n")


def crc_test():
    """
    Testing the CRCs calculated from the MCU given the data.
    :return:
    """
    expected_crc = [
        [0x8DEF02D2, 0xFFFFFFFF, 0xA73233A1],
        [0x6922DE36, 0x69CFF888, 0x62DA16ED],
        [0x7F895408, 0x92AFEA08, 0x0F985D9F],
        [0x1386B98B, 0xF0A60255, 0x3EFE2BDB],
        [0xCCD35A51, 0x2EDB8768, 0xC11DD514],
        [0x68573B80, 0x340906CE, 0x1BA4CFFE],
        [0x90BE537C, 0x119EC01E, 0xE56A21B5],
        [0xD6A17DE1, 0x4081A07B, 0xB156DBC1],
        [0xD63A56E7, 0x87D1A0FE, 0xDA68A034],
        [0xDB215790, 0x52B6228C, 0xA29B3299],
    ]
    data = bytes([0, 1, 2, 3, 4, 127, 128, 253, 254, 255])
    print("CRC test input:", data)
    error = 0
    for i in range(len(data)):
        arr = data[:i+1]
        crc1 = calc_crc_arr(arr, 0xffFFffFF, True)
        crc2 = calc_crc_arr(arr, 0, True)
        crc3 = calc_crc_arr(arr, 0x12345678, True)
        if (crc1, crc2, crc3) != tuple(expected_crc[i]):
            print("    [%d] %08X %08X *error" % (i, crc1, crc2))
            error += 1
    print("=>", "PASS" if error == 0 else "FAIL")


def find_sys_crc_address(map_filename, name):
    """
    Exit if the address is not found,
    otherwise return the crc address found in the map file
    e.g:
    _SystemCrc
    fff81828         4   data ,g         7
    :param map_filename:
    :param name: the variable name to search in the map file e.g. "_SystemCrc"
    :return:
    """
    found = 0
    with open(map_filename) as fh:
        for line in fh:
            line = line.strip()
            if found:
                address = line.split(" ")[0]
                ret = int(address, base=16)
                # print(line)
                return ret
            if name == line:
                print(line)
                found = 1  # next line will be the address info

    print("ERROR: fail to find CRC address variable")
    exit(1)


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Mot file parser')
    parser.add_argument('mot_filename', help="The mot filename")
    parser.add_argument('map_filename', help="The compiler generated map filename ")
    parser.add_argument('--dump', default=None, type=str, help="Dump raw image after CRC")
    parser.add_argument('--out_mot', default=None, type=str, help="Output mot filename")
    parser.add_argument('--sys_sha_variable_name',
                        help="The system CRC variable name to be look for in the map file",
                        type=str,
                        default="_SystemSHA256")
    parser.add_argument('--test', action="store_true", help="Run CRC test calculation")
    args = parser.parse_args()
    if args.test:
        crc_test()
        exit(1)

    # print("args.sys_crc_variable_name", args.sys_crc_variable_name)
    crc_address = find_sys_crc_address(args.map_filename, args.sys_sha_variable_name)
    print("Found %s at address 0x%08x" % (args.sys_sha_variable_name, crc_address))

    mot = MotFile.load_file(args.mot_filename, is_rx72m=True)
    crc = mot.calc_crc(crc_address, skipped_bytes=32)
    print(crc)
    if not mot.update_crc(crc_address, crc):
        print("ERROR fail to update crc")
        exit(1)

    if args.out_mot:
        mot.output_mot(args.out_mot)

    if args.dump:
        mot.dump(args.dump)


if __name__ == "__main__":
    main()
