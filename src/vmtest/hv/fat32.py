"""Partition and check private QEMU disks. QEMU vvfat can emit a FAT16 BPB even with fat:32."""
import struct
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path


def create_disk(path, mib):
    # 1 MiB alignment, 4 KiB clusters and two copies of the allocation table.
    start = 2048
    sectors = mib * 2048 - start
    reserved, spc = 32, 8
    # One FAT sector tracks 128 clusters, including two reserved entries.
    fat = (sectors - reserved + 2 * spc + 1025) // 1026
    clusters = (sectors - reserved - 2 * fat) // spc
    mbr = bytearray(512)
    boot = bytearray(512)
    info = bytearray(512)
    mbr[510:] = boot[510:] = info[510:] = b"\x55\xaa"
    struct.pack_into("<B3sB3sII", mbr, 446, 0, b"\x20\x21\0", 0x0c, b"\xfe\xff\xff", start, sectors)
    boot[:11] = b"\xeb\x58\x90MSWIN4.1"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, 512, spc, reserved, 2, 0, 0, 0xf8,
                     0, 63, 255, start, sectors)
    struct.pack_into("<IHHIHH", boot, 36, fat, 0, 0, 2, 1, 6)
    struct.pack_into("<BBBI11s8s", boot, 64, 0x80, 0, 0x29, 0x564d5445, b"NO NAME    ", b"FAT32   ")
    boot[90:92] = b"\xcd\x18"  # Non-bootable data disk.
    info[:4] = b"RRaA"
    struct.pack_into("<4sII", info, 484, b"rrAa", clusters - 1, 3)
    with path.open("xb") as disk:
        disk.truncate((start + sectors) * 512)
        disk.write(mbr)
        for offset in (0, 6):
            disk.seek((start + offset) * 512)
            disk.write(boot + info)
        for offset in (reserved, reserved + fat):
            disk.seek((start + offset) * 512)
            disk.write(struct.pack("<III", 0x0ffffff8, 0x0fffffff, 0x0fffffff))


def validate_volume(mbr, boot):
    if (len(mbr) != 512 or len(boot) != 512 or mbr[450] not in (0x0b, 0x0c)
            or mbr[510:] != b"\x55\xaa" or boot[510:] != mbr[510:]):
        raise ValueError("Expected a FAT32 first partition")
    start, length = struct.unpack_from("<II", mbr, 454)
    size, spc, reserved, tables, roots, small, _, fat16 = struct.unpack_from("<HBHBHHBH", boot, 11)
    hidden, total, fat = struct.unpack_from("<III", boot, 28)
    root, = struct.unpack_from("<I", boot, 44)
    clusters = (total - reserved - tables * fat) // (spc or 1)
    if (size != 512 or spc not in (1, 2, 4, 8, 16, 32, 64, 128) or not reserved
            or tables not in (1, 2) or roots or small or fat16 or not start or hidden != start
            or total > length or not 65525 <= clusters <= 0x0ffffff5
            or fat * 128 < clusters + 2 or not 2 <= root < clusters + 2):
        raise ValueError("Invalid FAT32 geometry on the guest disk")


def verify_disk(directory, image_tool, timeout, target):
    # Read the actual overlay, including its backing disk, before QEMU starts.
    with TemporaryDirectory(dir=directory) as temp:
        def sector(lba):
            path = Path(temp) / f"{lba}.bin"
            subprocess.run([image_tool, "dd", "-f", "qcow2", "-O", "raw", "if=scratch.qcow2",
                            f"of={path.resolve()}", "bs=512", f"skip={lba}", f"count={lba + 1}"],
                           cwd=directory, check=True, timeout=timeout)
            return path.read_bytes()

        mbr = sector(0)
        if target == "ws2003" and len(mbr) == 512 and mbr[450] == 7:
            lba, = struct.unpack_from("<I", mbr, 454)
            boot = sector(lba)
            if (not lba or mbr[510:] != b"\x55\xaa" or boot[510:] != mbr[510:]
                    or boot[3:11] != b"NTFS    "):
                raise ValueError("Expected an NTFS system partition")
            return "NTFS"
        if len(mbr) != 512 or mbr[450] not in (0x0b, 0x0c):
            raise ValueError("Expected a FAT32 first partition")
        validate_volume(mbr, sector(struct.unpack_from("<I", mbr, 454)[0]))
        return "FAT32"
