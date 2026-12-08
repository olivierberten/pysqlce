"""Page structures: logical page map, slotted data pages, table space maps."""

from __future__ import annotations

import struct
from typing import Dict, List, NamedTuple, Optional

from . import _format as F
from ._storage import PageStorage
from .errors import InvalidSdfError

_U16 = struct.Struct("<H").unpack_from
_U32 = struct.Struct("<I").unpack_from
_U64 = struct.Struct("<Q").unpack_from


def read_packed_slot(data: bytes, base: int, index: int) -> int:
    """Read the ``index``-th 20-bit value packed three per 64-bit word at ``base``."""
    word_offset = base + (index // 3) * F.PACKED_WORD_BYTES
    if word_offset + F.PACKED_WORD_BYTES > len(data):
        return 0
    return (_U64(data, word_offset)[0] >> (F.PACKED_SLOT_BITS * (index % 3))) & F.PACKED_SLOT_MASK


def read_packed_slots(data: bytes, base: int, max_slots: int) -> List[int]:
    """Read consecutive packed values, stopping at the 0xFFFFF terminator."""
    out = []
    for index in range(max_slots):
        word_offset = base + (index // 3) * F.PACKED_WORD_BYTES
        if word_offset + F.PACKED_WORD_BYTES > len(data):
            break
        value = (_U64(data, word_offset)[0] >> (F.PACKED_SLOT_BITS * (index % 3))) & F.PACKED_SLOT_MASK
        if value == F.LV_NULL_SLOT:
            break
        out.append(value)
    return out


def page_type(page: bytes) -> int:
    return page[F.PAGE_TYPE_OFFSET]


def owner_object_id(page: bytes) -> int:
    return page[F.OWNER_OBJECT_ID_OFFSET]


def logical_page_id(page: bytes) -> int:
    return _U32(page, F.LOGICAL_PAGE_ID_OFFSET)[0] & F.LOGICAL_PAGE_ID_MASK


class RowSlice(NamedTuple):
    slot: int
    data: bytes
    is_first_fragment: bool
    continuation_page: Optional[int]  # logical page id of the next fragment
    continuation_slot: int


def page_rows(page: bytes) -> List[RowSlice]:
    """List the live records of a slotted page, in slot order."""
    slot_count = _U32(page, F.SLOT_COUNT_OFFSET)[0] & F.SLOT_COUNT_MASK
    rows = []
    size = F.PAGE_SIZE
    for slot in range(slot_count):
        position = F.SLOT_ARRAY_BASE_INDEX - slot
        if position < 0:
            break
        slot_offset = F.SLOT_ENTRY_LENGTH * position
        flags = page[slot_offset + F.SLOT_ENTRY_FLAGS_OFFSET]
        if flags & F.SLOT_FLAG_GHOST:
            continue
        dword = _U32(page, slot_offset + F.SLOT_ENTRY_DWORD_OFFSET)[0]
        record_offset = dword & F.RECORD_OFFSET_MASK
        length_field = (dword >> F.RECORD_LENGTH_SHIFT) & F.RECORD_LENGTH_MASK
        if length_field <= F.RECORD_LENGTH_BIAS:
            continue
        start = record_offset + F.ROW_HEADER_LENGTH
        end = start + length_field - F.RECORD_LENGTH_BIAS
        if end > size or record_offset + F.ROW_CONTINUATION_OFFSET + 4 > size:
            continue
        cont = _U32(page, record_offset + F.ROW_CONTINUATION_OFFSET)[0]
        rows.append(RowSlice(
            slot,
            page[start:end],
            bool(flags & F.SLOT_FLAG_FIRST_FRAGMENT),
            (cont >> F.CONTINUATION_PAGE_SHIFT) if cont else None,
            cont & F.CONTINUATION_SLOT_MASK,
        ))
    return rows


class PageMap:
    """Translates logical page ids into physical page numbers (Map A / Map B pages)."""

    def __init__(self, storage: PageStorage):
        self._storage = storage
        self._map: Dict[int, int] = {}
        self._build()

    def _matches(self, page: bytes, expected_type: int, expected_logical_id: int) -> bool:
        return page_type(page) == expected_type and logical_page_id(page) == expected_logical_id

    def _build(self) -> None:
        storage = self._storage
        count = storage.page_count
        header = storage.page(0)
        map_a_physical = _U32(header, F.HEADER_MAP_A_PHYSICAL_PAGE_OFFSET)[0]
        if map_a_physical >= count:
            return
        map_a = storage.page(map_a_physical)
        if not self._matches(map_a, F.MAP_A_PAGE_TYPE, F.MAP_A_LOGICAL_ID):
            raise InvalidSdfError("header page Map A pointer does not reference a valid Map A page")
        mapping = self._map
        mapping[F.MAP_A_LOGICAL_ID] = map_a_physical

        def decode_map_b(physical: int, range_start: int) -> None:
            page = storage.page(physical)
            for i in range(F.MAP_B_RANGE_SPAN):
                target = read_packed_slot(page, F.MAP_B_DATA_OFFSET, i)
                if target and target < count:
                    mapping[range_start + i] = target

        map_b0 = read_packed_slot(map_a, F.MAP_A_DATA_OFFSET, 0)
        if not map_b0 or map_b0 >= count or not self._matches(storage.page(map_b0), F.MAP_B_PAGE_TYPE, F.MAP_B_LOGICAL_ID):
            raise InvalidSdfError("Map A slot 0 does not reference a valid Map B page")
        mapping[F.MAP_B_LOGICAL_ID] = map_b0
        decode_map_b(map_b0, F.MAP_B_RANGE_FIRST_LOGICAL_ID)

        # Map A slot i points to the Map B page with logical id 2 + i, which covers
        # logical ids [1027 + 1527 * i, 1027 + 1527 * (i + 1)).  (The C++ reference
        # starts at slot 2 and so mis-numbers every range after the first one,
        # which hides all tables of larger databases.)
        range_start = F.MAP_B_RANGE_FIRST_LOGICAL_ID + F.MAP_B_RANGE_SPAN
        index = 1
        while F.MAP_A_DATA_OFFSET + (index // 3) * F.PACKED_WORD_BYTES + F.PACKED_WORD_BYTES <= len(map_a):
            physical = read_packed_slot(map_a, F.MAP_A_DATA_OFFSET, index)
            if physical and physical < count and page_type(storage.page(physical)) == F.MAP_B_PAGE_TYPE:
                mapping[F.MAP_B_LOGICAL_ID + index] = physical
                decode_map_b(physical, range_start)
            range_start += F.MAP_B_RANGE_SPAN
            index += 1

    def physical(self, logical_id: int) -> Optional[int]:
        return self._map.get(logical_id)


def _bitmap_bit(page: bytes, bit: int) -> bool:
    offset = F.BITMAP_BITS_OFFSET + (bit >> 3)
    if offset >= len(page):
        return False
    return bool((page[offset] >> (bit & 7)) & 1)


def space_map_logical_ids(storage: PageStorage, page_map: PageMap, root: bytes) -> List[int]:
    """Logical ids of the heap pages of a table, read from its root page."""
    base = F.SPACE_MAP_BASE_OFFSET
    slot_base = base + F.SPACE_MAP_SLOTS_OFFSET
    region_end = base + F.SPACE_MAP_STRIDE
    count = _U32(root, base + F.SPACE_MAP_COUNT_OFFSET)[0]
    indirect = _U32(root, base + F.SPACE_MAP_INDIRECT_FLAG_OFFSET)[0]
    ids: List[int] = []

    if indirect == 0:
        for i in range(count):
            if slot_base + (i // 3) * F.PACKED_WORD_BYTES + F.PACKED_WORD_BYTES > region_end:
                break
            logical = read_packed_slot(root, slot_base, i)
            if logical:
                ids.append(logical)
        return ids

    # Indirect mode: each slot points to a bitmap page covering a group of pages.
    for group in range(F.SPACE_MAP_INDIRECT_GROUP_COUNT):
        if slot_base + (group // 3) * F.PACKED_WORD_BYTES + F.PACKED_WORD_BYTES > region_end:
            break
        bitmap_logical = read_packed_slot(root, slot_base, group)
        if not bitmap_logical:
            continue
        physical = page_map.physical(bitmap_logical)
        if physical is None:
            continue
        bitmap = storage.page(physical)
        if page_type(bitmap) != F.BITMAP_PAGE_TYPE:
            continue
        first = _U16(bitmap, F.BITMAP_FIRST_SET_OFFSET)[0]
        last = _U16(bitmap, F.BITMAP_LAST_SET_OFFSET)[0]
        for bit in range(first, last + 1):
            if _bitmap_bit(bitmap, bit):
                ids.append(bit + F.SPACE_MAP_INDIRECT_GROUP_SPAN * group)
    return ids


def heap_pages(storage: PageStorage, page_map: PageMap, root_logical_id: int) -> List[int]:
    """Physical page numbers holding the rows of the object rooted at ``root_logical_id``."""
    root_physical = page_map.physical(root_logical_id)
    if root_physical is None:
        return []
    root = storage.page(root_physical)
    if page_type(root) != F.TABLE_ROOT_PAGE_TYPE:
        return []
    pages = []
    for logical in space_map_logical_ids(storage, page_map, root):
        physical = page_map.physical(logical)
        if physical is not None:
            pages.append(physical)
    return pages


def root_row_count(storage: PageStorage, page_map: PageMap, root_logical_id: int) -> Optional[int]:
    root_physical = page_map.physical(root_logical_id)
    if root_physical is None:
        return None
    root = storage.page(root_physical)
    if page_type(root) != F.TABLE_ROOT_PAGE_TYPE:
        return None
    return _U32(root, F.TABLE_ROOT_CARDINALITY_OFFSET)[0]
