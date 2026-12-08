"""Phase 6 ext4 fixture helpers: simulate a real kernel delete and
craft a jbd2 journal by hand.

No loop devices and no mounting are available, so a real delete
(kernel truncate: extent tree zeroed, size 0, data blocks freed in
the bitmap) is simulated by patching the inode and the block bitmap
directly — exactly the on-disk state a real deletion leaves. The
journal is crafted the same way: a journal superblock, one descriptor
block, the pre-delete inode-table and directory blocks as data, and a
commit block, written into the journal inode's blocks.
"""
import hashlib
import struct
import subprocess
from pathlib import Path

from fixtures.build_test_images import _manifest, build_ext4_image


def _run(*args):
    r = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed: {r.stderr.strip()}")
    return r


def ext4_layout(path):
    """(block_size, inodes_per_group, inode_size, inode_table_block,
    block_bitmap_block) for group 0, plus the journal inode's blocks."""
    with open(path, "rb") as f:
        f.seek(1024)
        sb = f.read(1024)
    log_block_size = struct.unpack_from("<I", sb, 24)[0]
    block_size = 1024 << log_block_size
    inodes_per_group = struct.unpack_from("<I", sb, 40)[0]
    inode_size = struct.unpack_from("<H", sb, 88)[0] or 128
    desc_size = struct.unpack_from("<H", sb, 254)[0] or 32
    gdt_block = 2 if block_size == 1024 else 1
    with open(path, "rb") as f:
        f.seek(gdt_block * block_size)
        gdt = f.read(desc_size)
    block_bitmap = struct.unpack_from("<I", gdt, 0)[0]
    inode_table = struct.unpack_from("<I", gdt, 8)[0]
    return {
        "block_size": block_size,
        "inodes_per_group": inodes_per_group,
        "inode_size": inode_size,
        "inode_table": inode_table,
        "block_bitmap": block_bitmap,
        "journal_inum": struct.unpack_from("<I", sb, 224)[0],
    }


def ext4_inode_number(path, name):
    """Inode number of a root-directory file, from fls."""
    out = _run("fls", "-r", "-p", str(path)).stdout
    for line in out.splitlines():
        if line.rstrip().endswith(name):
            return int(line.split(":")[0].split()[-1])
    raise ValueError(f"{name} not found in fls output")


def ext4_inode_offset(path, number):
    layout = ext4_layout(path)
    index = number - 1  # group 0 only in these fixtures
    return (layout["inode_table"] * layout["block_size"]
            + index * layout["inode_size"]), layout


def ext4_data_blocks(path, number):
    """Data block numbers of an inode, from debugfs."""
    out = _run("debugfs", "-R", f"blocks <{number}>", str(path)).stdout
    return [int(x) for x in out.split()]


def _set_bitmap_bits(path, blocks, value):
    """Set (value=True) or clear (value=False) block-bitmap bits."""
    layout = ext4_layout(path)
    bs = layout["block_size"]
    with open(path, "r+b") as f:
        f.seek(layout["block_bitmap"] * bs)
        bitmap = bytearray(f.read(bs))
        for b in blocks:
            if value:
                bitmap[b // 8] |= 1 << (b % 8)
            else:
                bitmap[b // 8] &= ~(1 << (b % 8))
        f.seek(layout["block_bitmap"] * bs)
        f.write(bitmap)


def zero_ext4_inode_extents(path, name):
    """Simulate a real kernel delete of one file: zero the inode's
    extent tree (i_block, 60 bytes at offset 40), i_blocks_lo and
    i_size_lo, and free its data blocks in the block bitmap. The
    directory entry and dtime/links (set by debugfs rm) are untouched.
    Returns the file's former data blocks."""
    number = ext4_inode_number(path, name)
    blocks = ext4_data_blocks(path, number)
    off, layout = ext4_inode_offset(path, number)
    with open(path, "r+b") as f:
        f.seek(off)
        raw = bytearray(f.read(layout["inode_size"]))
        assert struct.unpack_from("<H", raw, 0)[0] & 0o170000 == 0o100000
        raw[40:100] = b"\x00" * 60  # i_block: extent tree gone
        struct.pack_into("<I", raw, 28, 0)  # i_blocks_lo
        struct.pack_into("<I", raw, 4, 0)  # i_size_lo
        f.seek(off)
        f.write(raw)
    _set_bitmap_bits(path, blocks, False)  # blocks freed, as on delete
    return blocks


def mark_ext4_blocks_allocated(path, name):
    """Mark one file's data blocks allocated in the bitmap (simulating
    reuse by a new file) without touching its inode."""
    number = ext4_inode_number(path, name)
    blocks = ext4_data_blocks(path, number)
    _set_bitmap_bits(path, blocks, True)
    return blocks


def destroy_ext4_dir_entry(path, name):
    """Remove a root-directory entry entirely, so only an inode-table
    scan can find the file.

    A live entry (in the rec_len chain) is removed by growing the
    previous entry's rec_len over it. An already-deleted entry (its
    name survives only in directory slack) is erased by zeroing its
    bytes in the slack.
    """
    layout = ext4_layout(path)
    bs = layout["block_size"]
    root_blocks = ext4_data_blocks(path, 2)
    with open(path, "r+b") as f:
        for block_no in root_blocks:
            f.seek(block_no * bs)
            data = bytearray(f.read(bs))
            # 1. Live chain.
            off = 0
            prev_off = None
            while off + 8 <= len(data):
                ino, rec_len, name_len, ftype = struct.unpack_from("<IHBB", data, off)
                if rec_len < 8 or off + rec_len > len(data):
                    break
                entry_name = bytes(data[off + 8:off + 8 + name_len]).decode(errors="replace")
                if entry_name == name and ino != 0:
                    struct.pack_into("<H", data, prev_off + 4,
                                     rec_len + struct.unpack_from("<H", data, prev_off + 4)[0])
                    data[off:off + rec_len] = b"\x00" * rec_len
                    f.seek(block_no * bs)
                    f.write(data)
                    return
                prev_off = off
                off += rec_len
            # 2. Slack: scan raw bytes for the name.
            needle = name.encode()
            idx = data.find(needle)
            if idx >= 0:
                # The entry starts 8 bytes before its name.
                start = idx - 8
                ino, rec_len, name_len, ftype = struct.unpack_from("<IHBB", data, start)
                if name_len == len(name) and 8 <= rec_len <= len(data) - start:
                    data[start:start + rec_len] = b"\x00" * rec_len
                    f.seek(block_no * bs)
                    f.write(data)
                    return
    raise ValueError(f"directory entry {name} not found")


def _journal_block_numbers(path):
    layout = ext4_layout(path)
    out = _run("debugfs", "-R", f"blocks <{layout['journal_inum']}>", str(path)).stdout
    return [int(x) for x in out.split()]


def build_ext4_journal_image(path, files, deleted):
    """ext4 image where ``deleted`` files were kernel-deleted (extent
    tree zeroed, blocks freed) but a crafted journal transaction still
    holds their pre-delete inode-table block and directory block.

    Returns a manifest with the deleted files' sizes/hashes and the
    journaled inode numbers.
    """
    build_ext4_image(path, files, [])
    manifest = _manifest(files, deleted)
    layout = ext4_layout(path)
    bs = layout["block_size"]
    # Snapshot the pre-delete blocks: the inode-table block holding the
    # deleted files' inodes, and the root directory's first block.
    numbers = {name: ext4_inode_number(path, name) for name in deleted}
    per_block = bs // layout["inode_size"]
    itable_blocks = {
        layout["inode_table"] + (n - 1) // per_block for n in numbers.values()
    }
    if len(itable_blocks) != 1:
        raise ValueError("journal fixture files must share one inode-table block")
    itable_block = itable_blocks.pop()
    root_block = ext4_data_blocks(path, 2)[0]
    with open(path, "rb") as f:
        f.seek(itable_block * bs)
        itable_copy = f.read(bs)
        f.seek(root_block * bs)
        dir_copy = f.read(bs)
        # Journal superblock (journal block 0), to copy and update.
        jblocks = _journal_block_numbers(path)
        f.seek(jblocks[0] * bs)
        jsb = bytearray(f.read(bs))
    # Delete for real (debugfs rm + zero the extent trees + free blocks).
    for name in deleted:
        _run("debugfs", "-w", "-R", f"rm /{name}", str(path))
        zero_ext4_inode_extents(path, name)
    # Craft one journal transaction: superblock, descriptor, data, commit.
    # Journal superblock: keep the existing fields, set sequence/start.
    struct.pack_into(">I", jsb, 24, 1)  # s_sequence
    struct.pack_into(">I", jsb, 28, 1)  # s_start (log starts at block 1)
    descriptor = bytearray(bs)
    struct.pack_into(">III", descriptor, 0, 0xC03B3998, 1, 1)
    tags = [(itable_block, 0), (root_block, 8)]  # (fs block, flags)
    for i, (fs_block, flags) in enumerate(tags):
        off = 12 + i * 12
        struct.pack_into(">IIHH", descriptor, off, fs_block, 0, flags, 0)
    commit = bytearray(bs)
    struct.pack_into(">III", commit, 0, 0xC03B3998, 2, 1)
    with open(path, "r+b") as f:
        f.seek(jblocks[0] * bs)
        f.write(jsb)
        f.seek(jblocks[1] * bs)
        f.write(descriptor)
        f.seek(jblocks[2] * bs)
        f.write(itable_copy)
        f.seek(jblocks[3] * bs)
        f.write(dir_copy)
        f.seek(jblocks[4] * bs)
        f.write(commit)
    manifest["journal_inodes"] = numbers
    return manifest
